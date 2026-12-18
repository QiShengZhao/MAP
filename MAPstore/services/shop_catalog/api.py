"""shop-catalog 微服务 —— 商品目录（分类 / 商品 / 规格 / 评价 / 图片）。

独立 FastAPI 应用，对外提供 /v1/shop/* 下的商品浏览能力。
"""
import logging
import re
import uuid
from contextlib import asynccontextmanager
from datetime import datetime
from typing import Annotated
from urllib.parse import parse_qsl, urlencode

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy import String, delete, func, or_, select, text, tuple_, update
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from MAPstore.runtime.auth import AuthContext, get_auth
from MAPstore.core.config import settings
from MAPstore.backend.domain.catalog_models import PlatformCategoryMapping, Product, ProductReview, ProductVariant, ShopBlogPost, ShopCategory, ShopImage, ShopNewsletterSubscriber, ShopReferral, ShopWishlistItem, ShopSavedSearch
from MAPstore.backend.domain.c4_product_model import ProductAttribute, ShopAttributeDef
from MAPstore.core.database import (
    get_db_for, set_platform_mapping_write_context, set_service_context,
    set_tenant_context,
)
from MAPstore.core.db_bindings import CATALOG
from MAPstore.core.trace import get_trace_id
from MAPstore.core.t15_signals import emit_persisted_t15_exception
from MAPstore.runtime.commerce_authority_client import commerce_authority_client as platform_client
from MAPstore.runtime.order_client import order_client
from MAPstore.core.cache import cached as _cached
from MAPstore.services.shop_common import (
    _load_products, _orders_page_url, _variant_label,
    _variant_price, _variant_public, _variant_weight, platform_tenant_id,
    resolve_shop_id, _resolve_variant, resolve_product_pricing,
)
from MAPstore.services.shop_catalog.search import apply_search
from MAPstore.services.shop_catalog.schema_security import public_catalog_scope

# 本服务只连自己的逻辑库；跨库数据一律走 RPC，不再直接 select 别人的表
get_db = get_db_for(CATALOG)

log = logging.getLogger("api.shop.catalog")
router = APIRouter(prefix="/v1/shop", tags=["shop-catalog"])


async def _catalog_zone_price(db, product, zone):
    """Read Catalog-owned market pricing without requiring a self RPC URL."""
    from MAPstore.backend.domain.catalog_models import ProductZonePrice
    return await db.scalar(select(ProductZonePrice).join(
        Product, Product.id == ProductZonePrice.product_id).where(
        Product.tenant_id == product.tenant_id,
        ProductZonePrice.product_id == product.id,
        ProductZonePrice.zone_id == zone.id))


def _brand_filter(brand: str):
    value = ProductAttribute.value_json["value"].as_string()
    return select(ProductAttribute.id).join(
        ShopAttributeDef,
        (ShopAttributeDef.id == ProductAttribute.attribute_def_id)
        & (ShopAttributeDef.tenant_id == ProductAttribute.tenant_id),
    ).where(
        ProductAttribute.product_id == Product.id,
        ProductAttribute.tenant_id == Product.tenant_id,
        ShopAttributeDef.key == "brand",
        ShopAttributeDef.active.is_(True),
        func.lower(func.trim(value)) == brand.strip().casefold(),
    ).exists()


async def _brand_options(db, stmt) -> list[str]:
    """Return real brand attributes from the current pre-search catalog scope."""
    scoped = stmt.subquery()
    value = ProductAttribute.value_json["value"].as_string()
    rows = await db.scalars(select(value).join(
        ShopAttributeDef,
        (ShopAttributeDef.id == ProductAttribute.attribute_def_id)
        & (ShopAttributeDef.tenant_id == ProductAttribute.tenant_id),
    ).where(
        ProductAttribute.product_id.in_(select(scoped.c.id)),
        ProductAttribute.tenant_id.in_(select(scoped.c.tenant_id)),
        ShopAttributeDef.key == "brand",
        ShopAttributeDef.active.is_(True),
    ))
    return sorted({str(item).strip() for item in rows if item and str(item).strip()}, key=str.casefold)


def _attribute_filter(attribute_key: str, attribute_value: str):
    value = ProductAttribute.value_json["value"].as_string()
    return select(ProductAttribute.id).join(
        ShopAttributeDef,
        (ShopAttributeDef.id == ProductAttribute.attribute_def_id)
        & (ShopAttributeDef.tenant_id == ProductAttribute.tenant_id),
    ).where(
        ProductAttribute.product_id == Product.id,
        ProductAttribute.tenant_id == Product.tenant_id,
        ShopAttributeDef.key == attribute_key.strip(),
        ShopAttributeDef.active.is_(True),
        func.lower(func.trim(value)) == attribute_value.strip().casefold(),
    ).exists()


async def _attribute_options(db, stmt) -> list[dict]:
    """Aggregate real attribute definitions and values before search/pagination."""
    scoped = stmt.subquery()
    value = ProductAttribute.value_json["value"].as_string()
    rows = (await db.execute(select(
        ShopAttributeDef.key, ShopAttributeDef.label, value,
    ).join(
        ProductAttribute,
        (ProductAttribute.attribute_def_id == ShopAttributeDef.id)
        & (ProductAttribute.tenant_id == ShopAttributeDef.tenant_id),
    ).where(
        ProductAttribute.product_id.in_(select(scoped.c.id)),
        ProductAttribute.tenant_id.in_(select(scoped.c.tenant_id)),
        ShopAttributeDef.active.is_(True),
        value.is_not(None),
    ))).all()
    grouped: dict[str, dict] = {}
    for key, label, raw_value in rows:
        if not key or raw_value is None or not str(raw_value).strip():
            continue
        item = grouped.setdefault(key, {"key": key, "label": label or key, "values": set()})
        item["values"].add(str(raw_value).strip())
    return [
        {"key": item["key"], "label": item["label"],
         "values": sorted(item["values"], key=str.casefold)}
        for item in sorted(grouped.values(), key=lambda entry: str(entry["key"]).casefold())
    ]

# 只读热点数据 TTL：商品/分类/列表页由前台高频拉取，Neon 跨洋往返单次
# 数百毫秒，进程内缓存可把 3~5s 的列表页降到毫秒级。商品变更后最多
# TTL 内生效（前台可接受）。multi-worker 部署时各进程独立缓存，效果不减。
_CACHE_TTL = 60.0


def slugify_product_name(name: str) -> str:
    """ASCII slug：小写、非字母数字压成连字符；中文名等空结果回落 p-{hex}。"""
    s = re.sub(r"[^a-z0-9]+", "-", (name or "").lower()).strip("-")[:80]
    return s or f"p-{uuid.uuid4().hex[:8]}"


async def allocate_product_slug(db, tenant_id: str, name: str, *,
                                slug: str | None = None,
                                exclude_id: str | None = None) -> str:
    """在租户内分配唯一 slug。显式 slug 优先，冲突加 6 位 hex 短后缀。"""
    base = slugify_product_name(slug or name)
    q = select(Product.slug).where(
        Product.tenant_id == tenant_id, Product.slug.is_not(None))
    if exclude_id:
        q = q.where(Product.id != exclude_id)
    taken = {row[0] for row in (await db.execute(q)).all() if row[0]}
    if base not in taken:
        return base
    for _ in range(16):
        cand = f"{base}-{uuid.uuid4().hex[:6]}"
        if cand not in taken:
            return cand
    return f"{base}-{uuid.uuid4().hex}"


async def _cached_list(key: str, ttl: float, fn):
    """缓存包装：序列化为可缓存结果（列表需包一层避免与 None 混淆）。"""
    return await _cached(key, ttl, fn)


def _search_market(country: str | None, zone_id: str | None) -> str:
    """Return only a bounded market label; never include query text in signals."""
    raw = (zone_id or country or "global").strip()
    return raw if zone_id else raw.upper()


async def _emit_catalog_search_failure(db, request: Request, *, tenant_id: str,
                                       country: str | None,
                                       zone_id: str | None) -> None:
    request_id = get_trace_id()
    correlation_id = request.headers.get("X-Correlation-Id") or request_id
    await emit_persisted_t15_exception(
        db, "search_error",
        request_id=request_id,
        correlation_id=correlation_id,
        tenant_id=tenant_id,
        merchant_id=tenant_id,
        market=_search_market(country, zone_id),
        source_db=CATALOG,
        trusted_tenant_id=tenant_id,
    )


async def _load_variants(db, product_ids: list[str]) -> dict[str, list[ProductVariant]]:
    """Catalog owner-side variant read; never RPC back into this same service."""
    if not product_ids:
        return {}
    rows = (await db.scalars(
        select(ProductVariant).join(Product, (Product.id == ProductVariant.product_id)
                                    & (Product.tenant_id == ProductVariant.tenant_id)).where(
            ProductVariant.product_id.in_(product_ids),
        ).order_by(ProductVariant.product_id, ProductVariant.sort_order,
                   ProductVariant.sku)
    )).all()
    grouped: dict[str, list[ProductVariant]] = {}
    for row in rows:
        group = grouped.setdefault(row.product_id, [])
        if row.active:
            group.append(row)
    return grouped


# ---------- 浏览（免登录） ----------
@router.get("/categories")
async def list_categories(shop: str | None = Query(None),
                          lang: str | None = Query(None),
                          request: Request = None,
                          db=Depends(get_db)):
    """分类树（免登录）：一级分类带 children，用于门面导航。
    shop 传店铺 slug 或租户 id；缺省为平台默认店铺。lang 传语种码
    （如 ja/zh-CN）时返回对应语言名称，缺失回落 name。"""
    shop_id = await resolve_shop_id(db, shop)
    lng = _resolve_lang(request, lang)
    key = f"cat:tree:{shop_id}:{lng}"

    async def _load():
        rows = (await db.scalars(select(ShopCategory).where(
            ShopCategory.tenant_id == shop_id, ShopCategory.active.is_(True))
            .order_by(ShopCategory.sort_order, ShopCategory.name))).all()
        counts = dict((await db.execute(
            select(Product.category_id, func.count()).where(
                Product.tenant_id == shop_id, Product.active.is_(True))
            .group_by(Product.category_id))).all())

        def node(c):
            return {"id": c.id, "slug": c.slug,
                    "name": _localized(getattr(c, "names", None), lng, c.name),
                    "description": c.description,
                    "product_count": counts.get(c.id, 0), "children": []}

        by_id = {c.id: node(c) for c in rows}
        roots = []
        for c in rows:
            item = by_id[c.id]
            parent = by_id.get(c.parent_id) if c.parent_id else None
            if parent:
                parent["children"].append(item)
                parent["product_count"] += item["product_count"]
            else:
                roots.append(item)
        return {"categories": roots}

    return await _cached(key, _CACHE_TTL, _load)






@router.get("/products")
async def list_products(category: str | None = Query(None),
                        shop: str | None = Query(None),
                        lang: str | None = Query(None),
                        q: str | None = Query(None, max_length=128),
                        sort: str | None = Query(None),
                        tag: str | None = Query(None, max_length=64),
                        collection: str | None = Query(None, max_length=64),
                        on_sale: bool | None = Query(None),
                        page: int = Query(1, ge=1),
                        page_size: int = Query(200, ge=1, le=500),
                        limit: int | None = Query(None, ge=1, le=500),
                        country: str | None = Query(None),
                        zone_id: str | None = Query(None),
                        brand: str | None = Query(None, max_length=128),
                        attribute_key: str | None = Query(None, max_length=64),
                        attribute_value: str | None = Query(None, max_length=128),
                        request: Request = None,
                        db=Depends(get_db)):
    """商品列表；category 可传分类 id 或 slug，含其下子分类的商品。
    shop 传店铺 slug 或租户 id（缺省平台默认店铺）；平台店铺也可显式
    传 'platform'。lang 传语种码（如 ja/zh-CN）时返回对应语言名称/描述，
    缺失回落英文。country / zone_id 用于返回对应市场币种与折算价。
    page/page_size 分页（默认 200 兼容门面一次性拉取），limit 为
    page_size 的别名（前台只取前 N 条时更直观）。

    筛选与排序（买家前台）：
    - q：按名称/描述模糊搜索（大小写不敏感）
    - tag / collection：按运营标签取货（Product.tags 数组包含该标签）
    - on_sale：只看有划线价且划线价高于售价的商品
    - sort：new（最新）/ rating（评分优先）/ price_asc / price_desc；
      缺省按创建时间倒序，与历史行为一致
    """
    shop_id = await resolve_shop_id(db, shop)
    if limit is not None:
        page_size = limit
    # 缓存键覆盖全部影响结果的参数；缺省（前台首页/列表）共享同一键
    cache_parts = [
        shop_id, category or "", (q or "").strip().lower(), (sort or "").strip(),
        (tag or "").strip(), (collection or "").strip(),
        on_sale or False, page, page_size, country or "", zone_id or "",
        (brand or "").strip().casefold(), _resolve_lang(request, lang),
        (attribute_key or "").strip(), (attribute_value or "").strip(),
    ]
    key = "cat:list:" + "|".join(str(x) for x in cache_parts)

    async def _load():
        stmt = select(Product).where(Product.tenant_id == shop_id,
                                     Product.active.is_(True))
        empty_facets = {
            "categories": [],
            "price_buckets": [],
            "tags": [],
            "brands": [],
            "attributes": [],
        }
        empty = {"products": [], "total": 0, "page": page, "page_size": page_size,
                 "facets": empty_facets, "fallback": False,
                 "suggestions": [], "did_you_mean": None}
        if category:
            ids = await _category_subtree_ids(db, shop_id, category)
            if not ids:
                return empty
            stmt = stmt.where(Product.category_id.in_(ids))
        if on_sale:
            stmt = stmt.where(Product.compare_at_price_cents > Product.price_cents)
        wanted_tag = (collection or tag or "").strip()
        if wanted_tag:
            stmt = stmt.where(_tag_filter(wanted_tag))
        if brand and brand.strip():
            stmt = stmt.where(_brand_filter(brand))
        attribute_scope = stmt
        if attribute_key and attribute_key.strip() and attribute_value and attribute_value.strip():
            stmt = stmt.where(_attribute_filter(attribute_key, attribute_value))
        brand_options = await _brand_options(db, stmt)
        attribute_options = await _attribute_options(db, attribute_scope)

        outcome = await apply_search(db, stmt, q, sort, tenant_id=shop_id, lang=_resolve_lang(request, lang))
        facets = {
            **outcome.facets,
            "brands": brand_options,
            "attributes": attribute_options,
        }

        async def _public_list(rows):
            variants = await _load_variants(db, [p.id for p in rows])
            ratings = await _rating_summary(db, [p.id for p in rows])
            lng = _resolve_lang(request, lang)
            out = []
            for p in rows:
                vs = variants.get(p.id, [])
                pricing = None
                if country or zone_id:
                    pricing = await resolve_product_pricing(
                        db, p, vs, country=country, zone_id=zone_id,
                        zone_price_reader=_catalog_zone_price)
                out.append(_product_public(p, vs, ratings.get(p.id), lng, pricing, has_variants=p.id in variants))
            return out

        if outcome.fallback:
            suggestions = await _public_list(outcome.suggestion_rows)
            return {
                "products": [], "total": 0, "page": page, "page_size": page_size,
                "facets": facets, "fallback": True,
                "suggestions": suggestions,
                "did_you_mean": outcome.did_you_mean,
            }

        # Rank the complete filtered catalog before pagination. Review aggregation
        # stays inside the selected tenant and includes published reviews only.
        ranked_stmt = outcome.stmt
        rating_order = None
        if (sort or "").strip() == "rating":
            review_scores = select(
                ProductReview.product_id,
                func.avg(ProductReview.rating).label("average"),
                func.count().label("count"),
            ).where(
                ProductReview.tenant_id == shop_id,
                ProductReview.status == "published",
            ).group_by(ProductReview.product_id).subquery()
            ranked_stmt = ranked_stmt.outerjoin(
                review_scores, review_scores.c.product_id == Product.id)
            rating_order = (
                func.coalesce(review_scores.c.average, 0).desc(),
                func.coalesce(review_scores.c.count, 0).desc(),
                Product.created_at.desc(),
            )
        order = {
            "rating": rating_order,
            "new": Product.created_at.desc(),
            "price_asc": Product.price_cents.asc(),
            "price_desc": Product.price_cents.desc(),
            "relevance": outcome.relevance_order or Product.created_at.desc(),
        }.get((sort or "").strip(), Product.created_at.desc())
        if not isinstance(order, tuple):
            order = (order,)
        # created_at 可能同毫秒打平（批量建品）；无副键时 OFFSET 分页顺序未定义，
        # 同一商品会跨页重复/丢失。id 仅保证稳定，不承诺打平时的先后语义
        order = (*order, Product.id.desc())
        rows = (await db.scalars(ranked_stmt.order_by(*order)
                                 .offset((page - 1) * page_size)
                                 .limit(page_size))).all()
        out = await _public_list(rows)
        return {"products": out, "total": outcome.total, "page": page,
                "page_size": page_size, "facets": facets,
                "fallback": False, "suggestions": [], "did_you_mean": None}

    try:
        return await _cached(key, _CACHE_TTL, _load)
    except HTTPException:
        # Validation, not-found shops/categories and other user-visible 4xx
        # responses are not service failures and must not page operations.
        raise
    except SQLAlchemyError:
        await _emit_catalog_search_failure(
            db, request, tenant_id=shop_id, country=country, zone_id=zone_id)
        raise HTTPException(503, "search unavailable; please retry") from None
    except Exception:  # noqa: BLE001 - unexpected Catalog search failure
        await _emit_catalog_search_failure(
            db, request, tenant_id=shop_id, country=country, zone_id=zone_id)
        raise HTTPException(503, "search unavailable; please retry") from None


def _tag_filter(tag: str):
    """Product.tags（JSON 数组）包含指定标签。

    JSON 数组的包含查询在 PostgreSQL / SQLite 上语法不通用，这里退回到
    文本匹配 `"tag"`：标签由运营在管理端从固定集合里选，不含引号与逗号，
    因此带引号的精确片段足以避免 kits / kits-pro 这类前缀误命中。
    """
    return func.cast(Product.tags, String).like(f'%"{tag}"%')


def _resolve_lang(request: Request, lang: str | None = None) -> str:
    """确定请求语言：优先 ?lang=，其次 Accept-Language 首个标签。"""
    if lang and lang.strip():
        return lang.strip()
    header = (request.headers.get("accept-language", "")
              if request is not None else "")
    return header.split(",")[0].split(";")[0].strip()






def _localized(d: dict | None, lang: str, fallback: str) -> str:
    """JSONB 多语言查找：精确 locale → 别名/主语言 → en → 原值。

    键大小写容忍；zh-Hant/pt-BR 等历史码经 normalize_locale 归一后与
    规范码（zh-TW/pt）互相命中。
    """
    if not lang or not isinstance(d, dict) or not d:
        return fallback
    from MAPstore.services.shop_common import normalize_locale
    keymap: dict[str, tuple] = {}
    for k, v in d.items():
        keymap.setdefault(normalize_locale(str(k)), (k, v))
    base = normalize_locale(lang)
    cands = [base]
    if "-" in base:
        cands.append(base.split("-")[0])
    cands.append("en")
    for c in cands:
        hit = keymap.get(c)
        if hit and hit[1]:
            return hit[1]
    return fallback






async def _category_subtree_ids(db, tenant_id: str, ident: str) -> list[str]:
    """按 id 或 slug 定位分类，返回它与其子分类的 id 集合。"""
    key = (ident or "").strip()
    if not key:
        return []
    rows = (await db.scalars(select(ShopCategory).where(
        ShopCategory.tenant_id == tenant_id,
        ShopCategory.active.is_(True)))).all()
    root = next((c for c in rows if c.id == key or c.slug == key), None)
    if not root:
        return []
    return [root.id] + [c.id for c in rows if c.parent_id == root.id]






async def _rating_summary(db, product_ids: list[str]) -> dict:
    """已发布评价的评分聚合：{product_id: {"average", "count"}}。"""
    if not product_ids:
        return {}
    rows = (await db.execute(
        select(ProductReview.product_id, func.avg(ProductReview.rating),
               func.count()).join(Product,
                   (ProductReview.product_id == Product.id) &
                   (ProductReview.tenant_id == Product.tenant_id)).where(
            ProductReview.product_id.in_(product_ids),
            ProductReview.status == "published")
        .group_by(ProductReview.product_id))).all()
    return {pid: {"average": round(float(avg or 0), 2), "count": int(cnt)}
            for pid, avg, cnt in rows}






_TAX_KEYS = ("net_cents", "gross_cents", "tax_cents", "tax_rate_bps",
             "display_mode", "tax_included_in_price", "tax_collected",
             "tax_kind")


def _tax_view(pricing: dict | None, display_cents: int) -> dict:
    """商品 JSON 的价税展示字段（B4-2）。

    **未传目的国时也要给全这几个键**，值回落到「按标价原样展示」。前端 pick()
    是白名单式的，键时有时无会让 PriceTag 在某些页面上拿到 undefined——那种
    缺陷只在特定路由 + 特定国家的组合下出现，最难复现。
    """
    if pricing:
        return {k: pricing[k] for k in _TAX_KEYS if k in pricing}
    return {"net_cents": display_cents, "gross_cents": display_cents,
            "tax_cents": 0, "tax_rate_bps": 0, "display_mode": "net",
            "tax_included_in_price": False, "tax_collected": False,
            "tax_kind": ""}


def _product_public(p: Product, variants: list, rating: dict | None = None,
                   lang: str = "", pricing: dict | None = None, *, has_variants: bool | None = None) -> dict:
    """商品公开视图；有规格时价格取最低价、库存取各 SKU 之和。
    lang 非空时名称/描述按 names/descriptions 本地化，缺失回落主档。"""
    has_variants = bool(getattr(p, "option_names", None)) or (bool(variants) if has_variants is None else has_variants)
    stock = sum(v.stock for v in variants) if has_variants else p.stock
    from MAPstore.services.sale_policy import policy, public_sale_policy
    cfg = policy(getattr(p, "sale_policy", None))
    sale = public_sale_policy(getattr(p, "sale_policy", None))
    if cfg.kind in {"digital", "subscription"}:
        stock = None  # digital availability is not invented warehouse stock
    elif cfg.kind == "preorder":
        stock = max(0, cfg.preorder_capacity - int(p.preorder_reserved or 0))
    available = (not has_variants or bool(variants)) and (stock is None or stock > 0)
    if cfg.kind == "preorder":
        from datetime import datetime, timezone
        current = datetime.now(timezone.utc)
        available = available and bool(cfg.sale_starts_at and cfg.sale_ends_at and cfg.dispatch_by
            and cfg.sale_starts_at <= current < cfg.sale_ends_at and current < cfg.dispatch_by)
    if pricing:
        return {
            **_tax_view(pricing, pricing["price_cents"]),
            "id": p.id,
            "slug": getattr(p, "slug", None) or p.id,
            "name": _localized(getattr(p, "names", None), lang, p.name),
            "description": _localized(getattr(p, "descriptions", None), lang,
                                       p.description or ""),
            "image_url": p.image_url,
            "price_cents": pricing["price_cents"],
            "price_from": pricing.get("price_from", False),
            "currency": pricing["currency"],
            "pricing_source": pricing.get("pricing_source", "base"),
            "zone_id": pricing.get("zone_id"),
            "zone_name": pricing.get("zone_name"),
            "warehouse": pricing.get("warehouse") or "",
            "stock": stock, "in_stock": available,
            "weight_g": p.weight_g,
            "category_id": getattr(p, "category_id", "") or "",
            "option_names": getattr(p, "option_names", None) or [],
            "has_variants": has_variants,
        "sale_policy": sale, "inventory_mode": cfg.kind, "purchase_limit": 99,
        "compare_at_price_cents": getattr(p, "compare_at_price_cents", 0) or 0,
        "tags": getattr(p, "tags", None) or [],
            "variants": pricing.get("variants") or [
                _variant_public(p, v) for v in variants],
            "rating": rating or {"average": 0, "count": 0},
        }
    prices = [_variant_price(p, v) for v in variants] or [p.price_cents]
    return {
        **_tax_view(None, min(prices)),
        "id": p.id,
        "slug": getattr(p, "slug", None) or p.id,
        "name": _localized(getattr(p, "names", None), lang, p.name),
        "description": _localized(getattr(p, "descriptions", None), lang,
                                  p.description or ""),
        "image_url": p.image_url,
        "price_cents": min(prices),
        "price_from": bool(variants) and len(set(prices)) > 1,
        "currency": p.currency, "stock": stock, "in_stock": available,
        "pricing_source": "base",
        "zone_id": None,
        "weight_g": p.weight_g,
        "category_id": getattr(p, "category_id", "") or "",
        "option_names": getattr(p, "option_names", None) or [],
            "has_variants": has_variants,
        "sale_policy": sale, "inventory_mode": cfg.kind, "purchase_limit": 99,
        "compare_at_price_cents": getattr(p, "compare_at_price_cents", 0) or 0,
        "tags": getattr(p, "tags", None) or [],
        "variants": [_variant_public(p, v) for v in variants],
        "rating": rating or {"average": 0, "count": 0},
    }


async def _resolve_public_product(db, shop_id: str, id_or_slug: str) -> Product:
    """仅在当前店铺解析。本店 ID 优先，即使已下架也不能改指向同名 slug。"""
    by_id = Product.id == id_or_slug
    p = await db.scalar(select(Product).where(
        Product.tenant_id == shop_id,
        or_(by_id, Product.slug == id_or_slug),
    ).order_by(by_id.desc()).limit(1))
    if p is None or not p.active:
        raise HTTPException(404, "product not found")
    return p


@router.get("/products/{product_id}")
async def product_detail(product_id: str, lang: str | None = Query(None),
                         shop: str | None = Query(None),
                         country: str | None = Query(None),
                         zone_id: str | None = Query(None),
                         request: Request = None, db=Depends(get_db)):
    """单品详情（免登录）：供商品详情页与分享链接使用。
    shop 传店铺 slug 或租户 id（缺省平台默认店铺）；商品必须属于该店铺。
    lang 传语种码时返回对应语言名称/描述，缺失回落英文；
    country / zone_id 用于返回对应市场币种与折算价。
    product_id 可以是主键 id 或 slug（同一租户内解析）。"""
    shop_id = await resolve_shop_id(db, shop)
    p = await _resolve_public_product(db, shop_id, product_id)
    variant_groups = await _load_variants(db, [p.id])
    variants = variant_groups.get(p.id, [])
    rating = (await _rating_summary(db, [p.id])).get(p.id)
    pricing = await resolve_product_pricing(
        db, p, variants, country=country, zone_id=zone_id,
        zone_price_reader=_catalog_zone_price)
    from MAPstore.services.shop_catalog.product_model import get_product_model
    model = await get_product_model(db, tenant_id=shop_id, product_id=p.id)
    data = _product_public(p, variants, rating, _resolve_lang(request, lang),
                           pricing, has_variants=p.id in variant_groups)
    data["model"] = model
    from MAPstore.runtime.erp_storefront_client import (
        commerce_erp_storefront_client as erp_storefront_client)
    images = await erp_storefront_client.product_images(tenant_id=shop_id, product_id=p.id)
    # Catalog's primary image remains authoritative after a merchant switches it.
    urls = list(dict.fromkeys([p.image_url, *(row["url"] for row in images)]))
    data["images"] = [{"url": url, "alt": ""} for url in urls if url]
    return data


# ---------- Marketplace merchant discovery ----------
def _public_shop(data: dict, lang: str = "") -> dict:
    # Explicit buyer-facing projection; RPC commission/contact data stays private.
    name = data.get("store_name") or ""
    shop = {
        "id": data.get("id", ""), "tenant_id": data.get("tenant_id", ""),
        "store_slug": data.get("store_slug", ""),
        "store_name": _localized(data.get("store_names"), lang, name),
        "store_logo": data.get("store_logo", ""),
        "description": data.get("description", ""),
        "product_count": data.get("product_count", 0),
    }
    # Only SellerShop's classification establishes ownership, never a name or slug.
    kind = data.get("commerce_kind")
    if kind in ("merchant", "self_operated"):
        shop["is_self_operated"] = kind == "self_operated"
        if shop["is_self_operated"] and name:
            shop["brand_name"] = name
    return shop


async def _shop_preview(db, tenant_id: str, lang: str) -> dict:
    """Use the existing per-tenant count query to also pick a public example.

    A missing, inactive or foreign category must not exclude an active product
    from the count or supply a label. Prefer the most populated active category.
    """
    category_size = func.count(ShopCategory.id).over(partition_by=ShopCategory.id)
    row = (await db.execute(select(
        func.count().over().label("product_count"),
        Product.name, Product.names, Product.image_url,
        ShopCategory.name.label("category"), ShopCategory.names.label("categories"),
    ).select_from(Product).outerjoin(
        ShopCategory, (ShopCategory.tenant_id == Product.tenant_id)
        & (ShopCategory.id == Product.category_id) & ShopCategory.active.is_(True),
    ).where(
        Product.tenant_id == tenant_id, Product.active.is_(True),
    ).order_by(
        category_size.desc(), (Product.image_url != "").desc(),
        Product.created_at.desc(), Product.id,
    ).limit(1))).first()
    if not row:
        return {"product_count": 0}
    return {"product_count": row.product_count, "preview": {
        "name": _localized(row.names, lang, row.name),
        "image_url": row.image_url,
        "category": _localized(row.categories, lang, row.category or ""),
    }}


@router.get("/shops")
async def list_shops(q: str = Query("", max_length=128),
                     page: int = Query(1, ge=1),
                     page_size: int = Query(24, ge=1, le=48),
                     lang: str | None = Query(None),
                     request: Request = None, db=Depends(get_db),
                     include_preview: bool = False):
    """Active merchant directory; paginate before tenant-scoped product counts."""
    lng = _resolve_lang(request, lang)
    rows = await platform_client.list_active_seller_shops(db)
    needle = q.strip().casefold()
    shops = []
    for row in rows:
        if row.get("status") != "active" or not row.get("tenant_id") or not row.get("store_slug"):
            continue
        shop = _public_shop(row, lng)
        if needle:
            names = (shop["store_name"], row.get("store_name") or "")
            if not any(needle in f"{name} {shop['store_slug']}".casefold() for name in names):
                continue
        shops.append(shop)
    shops.sort(key=lambda s: (s["store_name"].casefold(), s["store_slug"]))
    total = len(shops)
    selected = shops[(page - 1) * page_size:page * page_size]
    for shop in selected:
        await set_tenant_context(db, shop["tenant_id"])
        if include_preview:
            shop.update(await _shop_preview(db, shop["tenant_id"], lng))
            continue
        shop["product_count"] = int(await db.scalar(
            select(func.count()).select_from(Product).where(
                Product.tenant_id == shop["tenant_id"], Product.active.is_(True))) or 0)
    return {"shops": selected, "total": total, "page": page, "page_size": page_size}


@router.get("/shops/{slug}")
async def shop_detail(slug: str, lang: str | None = Query(None),
                      request: Request = None, db=Depends(get_db)):
    """店铺详情（免登录）：名称/logo/描述/在售商品数。
    lang 传语种码（如 ja/zh-CN）时 store_name 返回对应语言，缺失回落
    store_name 原值。"""
    data = await platform_client.seller_shop_by_slug(slug, db)
    if not data.get("exists") or data.get("status") != "active":
        raise HTTPException(404, "shop not found")
    tid = data["tenant_id"]
    await set_tenant_context(db, tid)
    shop = _public_shop(data, _resolve_lang(request, lang))
    shop["product_count"] = int(await db.scalar(
        select(func.count()).select_from(Product).where(
            Product.tenant_id == tid, Product.active.is_(True))) or 0)
    return {"shop": shop}


class PlatformCategoryMappingIn(BaseModel):
    platform_category_id: str = Field(min_length=1, max_length=36)
    merchant_shop: str = Field(min_length=1, max_length=128)
    merchant_category_id: str = Field(min_length=1, max_length=36)


def _platform_category_mapping_public(row: PlatformCategoryMapping) -> dict:
    return {
        "id": row.id,
        "platform_category_id": row.platform_category_id,
        "merchant_tenant_id": row.merchant_tenant_id,
        "merchant_category_id": row.merchant_category_id,
    }


async def _platform_category_curator(
    auth: AuthContext = Depends(get_auth), db=Depends(get_db),
) -> tuple[AuthContext, str]:
    if not auth.is_platform_admin:
        raise HTTPException(403, "platform category curator required")
    platform_id = await platform_tenant_id(db)
    if auth.tenant_id != platform_id:
        raise HTTPException(403, "platform tenant identity required")
    return auth, platform_id


@router.put("/marketplace/platform-category-mappings")
async def upsert_platform_category_mapping(
    body: PlatformCategoryMappingIn,
    curator: tuple[AuthContext, str] = Depends(_platform_category_curator),
    db=Depends(get_db),
):
    """Platform-only approval of a platform category to a merchant category."""
    auth, platform_id = curator
    merchant_id = await resolve_shop_id(db, body.merchant_shop)
    await set_tenant_context(db, platform_id)
    platform_category = await db.scalar(select(ShopCategory).where(
        ShopCategory.id == body.platform_category_id,
        ShopCategory.tenant_id == platform_id,
        ShopCategory.active.is_(True),
    ))
    if platform_category is None:
        raise HTTPException(404, "active platform category not found")
    await set_tenant_context(db, merchant_id)
    merchant_category = await db.scalar(select(ShopCategory).where(
        ShopCategory.id == body.merchant_category_id,
        ShopCategory.tenant_id == merchant_id,
        ShopCategory.active.is_(True),
    ))
    if merchant_category is None:
        raise HTTPException(404, "active merchant category not found")
    await set_platform_mapping_write_context(db, platform_id)
    row = await db.scalar(select(PlatformCategoryMapping).where(
        PlatformCategoryMapping.tenant_id == platform_id,
        PlatformCategoryMapping.merchant_tenant_id == merchant_id,
        PlatformCategoryMapping.platform_category_id == platform_category.id,
    ).with_for_update())
    if row is None:
        row = PlatformCategoryMapping(
            tenant_id=platform_id,
            platform_category_id=platform_category.id,
            merchant_tenant_id=merchant_id,
            merchant_category_id=merchant_category.id,
            created_by=auth.user_id,
        )
        db.add(row)
    else:
        row.platform_category_id = platform_category.id
        row.merchant_category_id = merchant_category.id
    await db.commit()
    return _platform_category_mapping_public(row)


@router.get("/marketplace/platform-category-mappings")
async def list_platform_category_mappings(
    platform_category_id: str | None = Query(None, max_length=36),
    page: int = Query(1, ge=1), page_size: int = Query(50, ge=1, le=100),
    curator: tuple[AuthContext, str] = Depends(_platform_category_curator),
    db=Depends(get_db),
):
    _, platform_id = curator
    await set_tenant_context(db, platform_id)
    stmt = select(PlatformCategoryMapping).where(
        PlatformCategoryMapping.tenant_id == platform_id)
    if platform_category_id:
        stmt = stmt.where(
            PlatformCategoryMapping.platform_category_id == platform_category_id)
    total = int(await db.scalar(select(func.count()).select_from(stmt.subquery())) or 0)
    rows = list((await db.scalars(stmt.order_by(
        PlatformCategoryMapping.platform_category_id,
        PlatformCategoryMapping.merchant_tenant_id,
        PlatformCategoryMapping.id,
    ).offset((page - 1) * page_size).limit(page_size))).all())
    return {"mappings": [_platform_category_mapping_public(row) for row in rows],
            "total": total, "page": page, "page_size": page_size}


@router.delete("/marketplace/platform-category-mappings/{mapping_id}")
async def delete_platform_category_mapping(
    mapping_id: str,
    curator: tuple[AuthContext, str] = Depends(_platform_category_curator),
    db=Depends(get_db),
):
    _, platform_id = curator
    await set_platform_mapping_write_context(db, platform_id)
    row = await db.scalar(select(PlatformCategoryMapping).where(
        PlatformCategoryMapping.id == mapping_id,
        PlatformCategoryMapping.tenant_id == platform_id,
    ).with_for_update())
    if row is None:
        raise HTTPException(404, "platform category mapping not found")
    await db.delete(row)
    await db.commit()
    return {"ok": True}


ShopSelector = Annotated[str | None, Query(max_length=128)]


async def _catalog_sellers(db, shop: str | None = None) -> dict[str, dict]:
    """An omitted shop preserves the marketplace API. Explicit stores never widen the scope."""
    rows = await platform_client.list_active_seller_shops(db)
    sellers = {s["tenant_id"]: s for s in rows
               if s.get("status") == "active" and s.get("tenant_id") and s.get("store_slug")}
    if shop is None:
        return sellers
    key = shop.strip()
    if key.lower() in ("", "self", "platform"):
        tenant = await platform_tenant_id(db)
        if tenant in sellers:
            return {tenant: sellers[tenant]}
        raise HTTPException(404, "shop not found")
    for tenant, seller in sellers.items():
        if seller["store_slug"] == key:
            return {tenant: seller}
    if re.fullmatch(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", key, re.I):
        tenant = key.lower()
        if tenant in sellers:
            return {tenant: sellers[tenant]}
    raise HTTPException(404, "shop not found")


@asynccontextmanager
async def _catalog_tenant_scope(db, tenant_id: str | None):
    """Use the selected shop's RLS context for tenant-only attributes and saved rows."""
    if tenant_id is None or db.get_bind().dialect.name != "postgresql":
        yield
        return
    previous = await db.scalar(text("SELECT current_setting('app.tenant_id', true)")) or ""
    bind = text("SELECT set_config('app.tenant_id', :tenant, true)")
    await db.execute(bind, {"tenant": tenant_id})
    try:
        yield
    except BaseException:
        await db.rollback()
        raise
    else:
        await db.execute(bind, {"tenant": previous})


@router.get("/marketplace/products")
async def marketplace_products(
    q: str = Query("", max_length=128),
    sort: str = Query("new", pattern="^(new|rating|price_asc|price_desc)$"),
    currency: str = Query("USD", pattern="^[A-Z]{3}$"),
    category: str | None = Query(None, max_length=128),
    platform_category_id: str | None = Query(None, max_length=36),
    min_price_cents: int | None = Query(None, ge=0),
    max_price_cents: int | None = Query(None, ge=0),
    brand: str | None = Query(None, max_length=128),
    attribute_key: str | None = Query(None, max_length=64),
    attribute_value: str | None = Query(None, max_length=128),
    page: int = Query(1, ge=1), page_size: int = Query(24, ge=1, le=48),
    on_sale: bool = Query(False),
    in_stock: bool = Query(False),
    min_rating: int | None = Query(None, ge=1, le=5),
    lang: str | None = Query(None), request: Request = None, db=Depends(get_db),
    shop: ShopSelector = None,
):
    """Public catalog of active sellers, optionally scoped to one shop before all filters.

    Registry eligibility is resolved on every request. No cached product page
    can keep a suspended merchant visible. A specific shop also supplies the
    tenant for brand and attribute lookups, without service-level access.
    """
    from sqlalchemy import case
    sellers = await _catalog_sellers(db, shop)
    empty = {"products": [], "total": 0, "page": page, "page_size": page_size,
             "currency": currency, "currencies": [], "fallback": False, "suggestions": [],
             "facets": {"brands": [], "attributes": []}}
    if not sellers:
        return empty
    if (min_price_cents is not None and max_price_cents is not None
            and min_price_cents > max_price_cents):
        raise HTTPException(422, "min_price_cents must not exceed max_price_cents")
    mapped_categories: list[tuple[str, str]] | None = None
    if platform_category_id:
        platform_id = await platform_tenant_id(db)
        async with _catalog_tenant_scope(db, platform_id):
            platform_category = await db.scalar(select(ShopCategory.id).where(
                ShopCategory.id == platform_category_id,
                ShopCategory.tenant_id == platform_id,
                ShopCategory.active.is_(True),
            ))
            if platform_category is None:
                return empty
            mapped_categories = list((await db.execute(select(
                PlatformCategoryMapping.merchant_tenant_id,
                PlatformCategoryMapping.merchant_category_id,
            ).where(
                PlatformCategoryMapping.tenant_id == platform_id,
                PlatformCategoryMapping.platform_category_id == platform_category_id,
                PlatformCategoryMapping.merchant_tenant_id.in_(sellers),
            ))).all())
        if not mapped_categories:
            return empty
    selected = next(iter(sellers)) if shop is not None else None
    async with public_catalog_scope(db, sellers), _catalog_tenant_scope(db, selected):
        base = select(Product).where(Product.active.is_(True), Product.tenant_id.in_(sellers))
        currencies = list((await db.scalars(select(Product.currency).where(
            Product.active.is_(True), Product.tenant_id.in_(sellers)
        ).distinct().order_by(Product.currency))).all())
        stmt = base.where(Product.currency == currency)
        # A card's displayed price is its lowest active exact SKU price.  Use
        # that same expression for price filtering and sorting so totals and
        # pages never disagree with the buyer-visible price.
        variant_min = select(func.min(case(
            (ProductVariant.price_cents > 0, ProductVariant.price_cents),
            else_=Product.price_cents,
        ))).where(ProductVariant.product_id == Product.id,
                  ProductVariant.tenant_id == Product.tenant_id,
                  ProductVariant.active.is_(True)).correlate(Product).scalar_subquery()
        price = func.coalesce(variant_min, Product.price_cents)
        if category:
            stmt = stmt.where(Product.category_id == category)
        if mapped_categories is not None:
            # Avoid tuple-IN bind expansion: SQLite cannot reliably bind a
            # list of composite tuples here, while PostgreSQL gains the same
            # hard condition through a portable disjunction.
            stmt = stmt.where(or_(*(
                (Product.tenant_id == tenant_id)
                & (Product.category_id == category_id)
                for tenant_id, category_id in mapped_categories
            )))
        if min_price_cents is not None:
            stmt = stmt.where(price >= min_price_cents)
        if max_price_cents is not None:
            stmt = stmt.where(price <= max_price_cents)
        if on_sale:
            stmt = stmt.where(Product.compare_at_price_cents > Product.price_cents)
        if brand and brand.strip():
            stmt = stmt.where(_brand_filter(brand))
        brand_options = await _brand_options(db, stmt)
        ratings = select(
            ProductReview.product_id, ProductReview.tenant_id,
            func.avg(ProductReview.rating).label("average"),
            func.count().label("count"),
        ).where(ProductReview.status == "published", ProductReview.tenant_id.in_(sellers)
        ).group_by(ProductReview.product_id, ProductReview.tenant_id).subquery()
        if in_stock:
            any_variants = select(ProductVariant.id).where(
                ProductVariant.product_id == Product.id,
                ProductVariant.tenant_id == Product.tenant_id)
            active_variants = any_variants.where(ProductVariant.active.is_(True))
            # An SPU's stale stock must not override its active SKU inventory.
            stmt = stmt.where(Product.sale_policy["kind"].as_string().in_(["digital", "subscription"])
                              | ((Product.sale_policy["kind"].as_string() == "preorder") & (Product.sale_policy["preorder_capacity"].as_integer() > Product.preorder_reserved))
                              | active_variants.where(ProductVariant.stock > 0).exists()
                              | (~any_variants.exists() & (Product.stock > 0)))
        if sort == "rating" or min_rating is not None:
            stmt = stmt.outerjoin(ratings,
                (ratings.c.product_id == Product.id) & (ratings.c.tenant_id == Product.tenant_id))
        if min_rating is not None:
            stmt = stmt.where(ratings.c.average >= min_rating)
        attribute_scope = stmt
        if attribute_key and attribute_key.strip() and attribute_value and attribute_value.strip():
            stmt = stmt.where(_attribute_filter(attribute_key, attribute_value))
        attribute_options = await _attribute_options(db, attribute_scope)
        # All hard filters precede search, count, fuzzy suggestions and pagination.
        outcome = await apply_search(db, stmt, q, sort, tenant_id=None, include_facets=False, lang=_resolve_lang(request, lang))
        ranked = outcome.stmt
        # Match the public card's minimum effective active variant price.
        order = {
            'new': (Product.created_at.desc(),),
            'rating': (func.coalesce(ratings.c.average, 0).desc(),
                       func.coalesce(ratings.c.count, 0).desc(), Product.created_at.desc()),
            'price_asc': (price.asc(),), 'price_desc': (price.desc(),),
        }[sort]
        products = list((await db.scalars(ranked.order_by(*order, Product.id.desc())
                          .offset((page - 1) * page_size).limit(page_size))).all())
        # Fuzzy suggestions must carry exactly the same seller identity as hits.
        all_rows = products + list(outcome.suggestion_rows)
        variants = await _load_variants(db, [p.id for p in all_rows])
        summary = await _rating_summary(db, [p.id for p in all_rows])
        lng = _resolve_lang(request, lang)
        def public(p):
            data = _product_public(p, variants.get(p.id, []), summary.get(p.id), lng, has_variants=p.id in variants)
            seller = sellers[p.tenant_id]
            data['seller'] = {'tenant_id': p.tenant_id, 'store_slug': seller['store_slug'],
                              'store_name': _localized(seller.get('store_names'), lng,
                                                       seller.get('store_name', ''))}
            return data
        return {**empty, 'products': [public(p) for p in products], 'total': outcome.total,
                'currencies': currencies, 'fallback': outcome.fallback,
                'facets': {**outcome.facets, 'brands': brand_options,
                           'attributes': attribute_options},
                'suggestions': [public(p) for p in outcome.suggestion_rows],
                'did_you_mean': outcome.did_you_mean}


# ---------- 商品评价 ----------






# ---------- 商品评价 ----------
class ReviewIn(BaseModel):
    order_item_id: str
    rating: int = Field(..., ge=1, le=5)
    title: str = Field("", max_length=128)
    body: str = Field("", max_length=2000)
    display_name: str = Field("", max_length=64)
    photos: list = Field(default_factory=list)






def _review_public(r: ProductReview) -> dict:
    return {"id": r.id, "rating": r.rating, "title": r.title, "body": r.body,
            "display_name": r.display_name or "Anonymous",
            "variant_sku": r.variant_sku, "reply": r.reply,
            "photos": list(getattr(r, "photos", None) or []),
            "created_at": r.created_at.isoformat()}


async def _buyer_reviews(db, user_id: str) -> list:
    """Authenticated buyer's reviews can span seller-owned Catalog rows.

    The caller supplies the verified JWT subject, never a request selector.
    Elevation is transaction-local and surrounds this user-filtered SELECT only.
    """
    postgres = db.get_bind().dialect.name == "postgresql"
    previous = ""
    if postgres:
        previous = await db.scalar(text(
            "SELECT current_setting('app.is_service', true)")) or ""
        await db.execute(text("SELECT set_config('app.is_service', 'true', true)"))
    try:
        return list((await db.scalars(select(ProductReview).where(
            ProductReview.user_id == user_id)
            .order_by(ProductReview.created_at.desc()))).all())
    finally:
        if postgres:
            await db.execute(text("SELECT set_config('app.is_service', :value, true)"),
                             {"value": previous})






@router.get("/products/{product_id}/reviews")
async def list_product_reviews(product_id: str, limit: int = Query(50, le=200),
                               shop: str | None = Query(None),
                               db=Depends(get_db)):
    """商品评价列表（免登录）：只返回审核通过的。id 或 slug 均可。"""
    shop_id = await resolve_shop_id(db, shop)
    p = await _resolve_public_product(db, shop_id, product_id)
    rows = (await db.scalars(select(ProductReview).where(
        ProductReview.tenant_id == shop_id,
        ProductReview.product_id == p.id,
        ProductReview.status == "published")
        .order_by(ProductReview.created_at.desc()).limit(limit))).all()
    summary = (await _rating_summary(db, [p.id])).get(
        p.id, {"average": 0, "count": 0})
    buckets = {n: 0 for n in range(1, 6)}
    for r in rows:
        buckets[r.rating] = buckets.get(r.rating, 0) + 1
    return {"summary": summary, "histogram": buckets,
            "reviews": [_review_public(r) for r in rows]}






@router.get("/reviewable")
async def list_reviewable_items(auth: AuthContext = Depends(get_auth),
                                db=Depends(get_db)):
    """待评价清单：已妥投订单里尚未评价的行。

    订单数据归 order 域——经 service_client 取（单库直查 / 分库 RPC），
    本服务只掌握「哪些行已经评过」。
    """
    items = await order_client.delivered_items(auth.user_id, db=db)
    if not items:
        return {"items": []}
    done = {r.order_item_id for r in await _buyer_reviews(db, auth.user_id)}
    return {"items": [{
        "order_item_id": i["order_item_id"], "order_id": i["order_id"],
        "order_no": i["order_no"],
        "product_id": i["product_id"], "product_name": i["product_name"],
        "variant_label": i["variant_label"],
    } for i in items if i["order_item_id"] not in done]}






@router.post("/reviews")
async def create_review(req: ReviewIn, auth: AuthContext = Depends(get_auth),
                        db=Depends(get_db)):
    """提交评价：必须是本人已妥投订单里的行，每行只能评一次。

    先入 pending 由管理端审核，避免刷评与不当内容直接上线。
    """
    # 归属与妥投状态由 order 域校验；不属于本人的行返回 None（对外统一 404）
    item = await order_client.review_item(
        req.order_item_id, auth.user_id, db=db)
    if not item:
        raise HTTPException(404, "order item not found")
    if not item["delivered"]:
        raise HTTPException(409, "only delivered orders can be reviewed")
    seller_id = item.get("seller_tenant_id")
    if not seller_id:
        raise HTTPException(503, "verified order seller unavailable")
    await set_tenant_context(db, seller_id)
    product = await db.scalar(select(Product).where(
        Product.id == item["product_id"], Product.tenant_id == seller_id))
    if not product:
        raise HTTPException(404, "purchased product not found")
    dup = await db.scalar(select(ProductReview).where(
        ProductReview.order_item_id == req.order_item_id))
    if dup:
        raise HTTPException(409, "this item has already been reviewed")
    user = await platform_client.user_brief(auth.user_id, db=db)
    name = req.display_name.strip() or user["email"].split("@")[0]
    from MAPstore.services.shop_catalog.ugc import validate_review_photos
    try:
        photos = validate_review_photos(req.photos)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    review = ProductReview(
        tenant_id=seller_id, product_id=item["product_id"],
        variant_sku=item["variant_sku"],
        user_id=auth.user_id, order_id=item["order_id"],
        order_item_id=req.order_item_id,
        rating=req.rating, title=req.title.strip(), body=req.body.strip(),
        display_name=name, photos=photos)
    db.add(review)
    await db.commit()
    return {"ok": True, "review_id": review.id, "status": review.status}






@router.get("/my-reviews")
async def my_reviews(auth: AuthContext = Depends(get_auth), db=Depends(get_db)):
    rows = await _buyer_reviews(db, auth.user_id)
    return {"reviews": [{**_review_public(r), "status": r.status,
                         "product_id": r.product_id} for r in rows]}


# ---------- 退货（RMA） ----------




# ---------- 商品图片（公开访问） ----------




# ---------- 退货（RMA） ----------




# --------------------------------------------------------------------------
# 合集（sale / new / trending / 任意运营标签）
# --------------------------------------------------------------------------
# 计算型合集：不依赖运营打标，直接由商品数据推导，保证前台永远有货可展
_COMPUTED_COLLECTIONS = ("sale", "new", "trending", "all")


@router.get("/collections/{handle}")
async def collection_products(handle: str,
                              shop: str | None = Query(None),
                              lang: str | None = Query(None),
                              limit: int = Query(60, ge=1, le=200),
                              request: Request = None,
                              db=Depends(get_db)):
    """商品合集：`sale` 有划线价、`new` 最新上架、`trending` 评分优先、
    `all` 全部；其余 handle 一律按运营标签（Product.tags）取货。

    合集是前台的营销位，取不到货返回空列表而不是 404——handle 由前端路由
    写死，404 会让整个页面报错，而空合集只是这一栏不展示。
    """
    key = (handle or "").strip().lower()
    shop_id = await resolve_shop_id(db, shop)
    stmt = select(Product).where(Product.tenant_id == shop_id,
                                 Product.active.is_(True))
    if key == "sale":
        stmt = stmt.where(Product.compare_at_price_cents > Product.price_cents)
    elif key not in _COMPUTED_COLLECTIONS:
        stmt = stmt.where(_tag_filter(key))

    total = await db.scalar(select(func.count()).select_from(stmt.subquery()))
    rows = (await db.scalars(
        stmt.order_by(Product.created_at.desc()).limit(limit))).all()
    variants = await _load_variants(db, [p.id for p in rows])
    ratings = await _rating_summary(db, [p.id for p in rows])
    if key == "trending":
        rows = sorted(rows, key=lambda p: (
            -(ratings.get(p.id) or {}).get("average", 0),
            -(ratings.get(p.id) or {}).get("count", 0)))
    lng = _resolve_lang(request, lang)
    return {"handle": key, "total": total, "products": [
        _product_public(p, variants.get(p.id, []), ratings.get(p.id), lng, has_variants=p.id in variants)
        for p in rows]}


# --------------------------------------------------------------------------
# 全站评价流（晒单页）
# --------------------------------------------------------------------------
@router.get("/reviews")
async def list_all_reviews(shop: str | None = Query(None),
                           limit: int = Query(30, ge=1, le=100),
                           offset: int = Query(0, ge=0),
                           min_rating: int = Query(1, ge=1, le=5),
                           db=Depends(get_db)):
    """全站已发布评价（含所属商品名与图，供晒单墙展示）。

    只查本店铺商品的评价：评价表不带店铺维度，先取本店商品 id 再过滤，
    否则多商家平台上会把别家店的评价混进来。
    """
    shop_id = await resolve_shop_id(db, shop)
    pids = list((await db.scalars(select(Product.id).where(
        Product.tenant_id == shop_id, Product.active.is_(True)))).all())
    if not pids:
        return {"reviews": [], "total": 0}
    base = select(ProductReview).where(
        ProductReview.product_id.in_(pids),
        ProductReview.status == "published",
        ProductReview.rating >= min_rating)
    total = await db.scalar(select(func.count()).select_from(base.subquery()))
    rows = (await db.scalars(base.order_by(ProductReview.created_at.desc())
                             .offset(offset).limit(limit))).all()
    products = await _load_products(db, [r.product_id for r in rows])
    out = []
    for r in rows:
        p = products.get(r.product_id)
        out.append({**_review_public(r), "product_id": r.product_id,
                    "product_name": p.name if p else "",
                    "product_image_url": p.image_url if p else ""})
    return {"reviews": out, "total": total}


# --------------------------------------------------------------------------
# 品牌志 / 博客
# --------------------------------------------------------------------------
def _post_public(post: ShopBlogPost, lang: str = "",
                 with_body: bool = False) -> dict:
    data = {
        "id": post.id, "slug": post.slug,
        "title": _localized(post.titles, lang, post.title),
        "excerpt": _localized(post.excerpts, lang, post.excerpt),
        "cover_url": post.cover_url, "author": post.author, "tag": post.tag,
        "published_at": post.published_at.isoformat()
        if post.published_at else None,
    }
    if with_body:
        data["body"] = _localized(post.bodies, lang, post.body)
    return data


@router.get("/blog")
async def list_blog_posts(shop: str | None = Query(None),
                          lang: str | None = Query(None),
                          tag: str | None = Query(None, max_length=64),
                          limit: int = Query(20, ge=1, le=100),
                          offset: int = Query(0, ge=0),
                          request: Request = None, db=Depends(get_db)):
    """已发布文章列表（免登录）。草稿对前台不可见。"""
    shop_id = await resolve_shop_id(db, shop)
    stmt = select(ShopBlogPost).where(
        ShopBlogPost.tenant_id == shop_id,
        ShopBlogPost.status == "published")
    if tag and tag.strip():
        stmt = stmt.where(ShopBlogPost.tag == tag.strip())
    total = await db.scalar(select(func.count()).select_from(stmt.subquery()))
    rows = (await db.scalars(stmt.order_by(ShopBlogPost.published_at.desc())
                             .offset(offset).limit(limit))).all()
    lng = _resolve_lang(request, lang)
    return {"posts": [_post_public(p, lng) for p in rows], "total": total}


@router.get("/blog/{slug}")
async def blog_post_detail(slug: str, shop: str | None = Query(None),
                           lang: str | None = Query(None),
                           request: Request = None, db=Depends(get_db)):
    """文章详情（免登录），返回正文。"""
    shop_id = await resolve_shop_id(db, shop)
    post = await db.scalar(select(ShopBlogPost).where(
        ShopBlogPost.tenant_id == shop_id, ShopBlogPost.slug == slug,
        ShopBlogPost.status == "published"))
    if not post:
        raise HTTPException(404, "post not found")
    return _post_public(post, _resolve_lang(request, lang), with_body=True)


# --------------------------------------------------------------------------
# 营销互动：订阅 / 推荐有礼
# --------------------------------------------------------------------------
class NewsletterIn(BaseModel):
    email: EmailStr
    lang: str = Field("", max_length=16)
    shop: str = Field("", max_length=64)


@router.post("/newsletter/subscribe")
async def subscribe_newsletter(req: NewsletterIn, db=Depends(get_db)):
    """邮件订阅（免登录）。

    重复订阅不报错也不新建行：同一邮箱再次提交视为「重新激活」，把
    unsubscribed 改回 subscribed 即可——对用户而言两次点击都该成功。
    """
    shop_id = await resolve_shop_id(db, req.shop or None)
    email = req.email.strip().lower()
    row = await db.scalar(select(ShopNewsletterSubscriber).where(
        ShopNewsletterSubscriber.tenant_id == shop_id,
        ShopNewsletterSubscriber.email == email))
    if row:
        row.status = "subscribed"
        if req.lang:
            row.lang = req.lang
    else:
        db.add(ShopNewsletterSubscriber(
            tenant_id=shop_id, email=email, lang=req.lang))
    await db.commit()
    # Marketing consent is ERP-owned. Keep Catalog's acquisition record even
    # if ERP is temporarily unavailable; the flow runner fails closed when its
    # consent ledger is missing, so an outage can never turn into an unwanted
    # send.
    try:
        from MAPstore.runtime.erp_marketing_client import commerce_erp_marketing_client
        await commerce_erp_marketing_client.record_email_consent(
            tenant_id=shop_id, email=email, status="subscribed",
            source="storefront_newsletter_form")
        await commerce_erp_marketing_client.ingest_event({
            "tenant_id": shop_id,
            "event_type": "newsletter_subscribed",
            "event_key": f"newsletter:{shop_id}:{email}",
            "email": email,
            "properties": {"lang": req.lang, "source": "storefront"},
        })
    except Exception:  # noqa: BLE001 - acquisition survives ERP outage
        log.exception("newsletter consent sync unavailable tenant=%s",
                      shop_id)
    return {"ok": True}


@router.post("/newsletter/unsubscribe")
async def unsubscribe_newsletter(req: NewsletterIn, db=Depends(get_db)):
    """Honor a one-click email opt-out even if the local list has no row.

    Keeping a suppression row is intentional: deleting or ignoring an unknown
    address could let a later import silently subscribe it again. ERP receives
    the same authoritative state and appends the consent change to its audit
    history. The response is non-enumerating.
    """
    shop_id = await resolve_shop_id(db, req.shop or None)
    email = req.email.strip().lower()
    row = await db.scalar(select(ShopNewsletterSubscriber).where(
        ShopNewsletterSubscriber.tenant_id == shop_id,
        ShopNewsletterSubscriber.email == email))
    if row:
        row.status = "unsubscribed"
    else:
        db.add(ShopNewsletterSubscriber(
            tenant_id=shop_id, email=email, lang=req.lang,
            status="unsubscribed", source="one_click_unsubscribe"))
    await db.commit()
    try:
        from MAPstore.runtime.erp_marketing_client import commerce_erp_marketing_client
        await commerce_erp_marketing_client.record_email_consent(
            tenant_id=shop_id, email=email, status="unsubscribed",
            source="storefront_one_click_unsubscribe")
    except Exception:  # noqa: BLE001 - local suppression remains fail-closed
        log.exception("newsletter unsubscribe sync unavailable tenant=%s",
                      shop_id)
    return {"ok": True}


class ReferralIn(BaseModel):
    email: EmailStr
    friend_email: EmailStr
    shop: str = Field("", max_length=64)


def _referral_code(tenant_id: str, email: str) -> str:
    """按 (店铺, 邀请人) 稳定派生邀请码：同一个人永远拿到同一个码，
    已经分享出去的链接不会因为再次提交而失效。"""
    import hashlib
    raw = f"{tenant_id}:{email.strip().lower()}".encode()
    return "MAP" + hashlib.sha256(raw).hexdigest()[:8].upper()


@router.post("/referrals")
async def create_referral(req: ReferralIn, db=Depends(get_db)):
    """推荐有礼（免登录）：登记邀请关系并返回稳定邀请码。"""
    email = req.email.strip().lower()
    friend = req.friend_email.strip().lower()
    if email == friend:
        raise HTTPException(400, "cannot refer yourself")
    shop_id = await resolve_shop_id(db, req.shop or None)
    code = _referral_code(shop_id, email)
    exists = await db.scalar(select(ShopReferral).where(
        ShopReferral.tenant_id == shop_id, ShopReferral.email == email,
        ShopReferral.friend_email == friend))
    if not exists:
        db.add(ShopReferral(tenant_id=shop_id, email=email,
                            friend_email=friend, code=code))
        await db.commit()
    try:
        from MAPstore.runtime.erp_marketing_client import commerce_erp_marketing_client
        await commerce_erp_marketing_client.ingest_event({
            "tenant_id": shop_id,
            "event_type": "referral_created",
            "event_key": f"referral:{shop_id}:{email}:{friend}",
            "email": email,
            "properties": {"friend_email": friend, "code": code},
        })
    except Exception:  # noqa: BLE001 - referral row is the source of truth
        log.exception("referral marketing event unavailable tenant=%s",
                      shop_id)
    return {"ok": True, "code": code}


# --------------------------------------------------------------------------
# 心愿单（登录用户；未登录由前端 localStorage 兜底）
# --------------------------------------------------------------------------
WishlistProductId = Annotated[str, Field(min_length=1, max_length=36, pattern=r"^[^\s\x00]+$")]


class WishlistIn(BaseModel):
    product_id: WishlistProductId


class WishlistProductsIn(BaseModel, extra="forbid"):
    product_ids: list[WishlistProductId] = Field(max_length=100)


_SAVED_SEARCH_SORTS = {"new", "rating", "price_asc", "price_desc"}


def normalize_saved_search(raw: str) -> str:
    """Canonicalize only real catalog filters; reject empty or unknown searches."""
    values = dict(parse_qsl(raw or "", keep_blank_values=False, max_num_fields=32))
    q = values.get("q", "").strip()[:128]
    if not q:
        raise HTTPException(422, "saved search requires q")
    safe: list[tuple[str, str]] = [("q", q)]
    for key, limit in (("sort", 16), ("category", 128), ("brand", 128),
                       ("attribute_key", 64), ("attribute_value", 128)):
        value = values.get(key, "").strip()[:limit]
        if value and (key not in {"sort"} or value in _SAVED_SEARCH_SORTS):
            if key not in {"attribute_key", "attribute_value"} or values.get("attribute_key") and values.get("attribute_value"):
                safe.append((key, value))
    currency = values.get("currency", "").upper()
    if re.fullmatch(r"[A-Z]{3}", currency):
        safe.append(("currency", currency))
    if values.get("in_stock") == "true":
        safe.append(("in_stock", "true"))
    rating = values.get("min_rating", "")
    if re.fullmatch(r"[1-5]", rating):
        safe.append(("min_rating", rating))
    prices: dict[str, int] = {}
    for key in ("min_price_cents", "max_price_cents"):
        value = values.get(key, "")
        if re.fullmatch(r"\d{1,10}", value or "") and int(value) <= 2_147_483_647:
            prices[key] = int(value)
    if "min_price_cents" in prices and "max_price_cents" in prices and prices["min_price_cents"] > prices["max_price_cents"]:
        prices.pop("max_price_cents")
    safe.extend((key, str(prices[key])) for key in ("min_price_cents", "max_price_cents") if key in prices)
    country = values.get("country", "").upper()
    if re.fullmatch(r"[A-Z]{2}", country):
        safe.append(("country", country))
    return urlencode(safe)


class SavedSearchIn(BaseModel):
    query: str = Field(..., min_length=1, max_length=300)
    search: str = Field(..., min_length=1, max_length=2048)


class SavedSearchRenameIn(BaseModel):
    query: str = Field(..., min_length=1, max_length=300)


def _saved_search_public(row: ShopSavedSearch) -> dict:
    return {"id": row.id, "query": row.query, "search": row.search,
            "created_at": row.created_at.isoformat(),
            "updated_at": row.updated_at.isoformat()}


@router.get("/saved-searches")
async def list_saved_searches(page: int = Query(1, ge=1),
                              page_size: int = Query(12, ge=1, le=24),
                              auth: AuthContext = Depends(get_auth),
                              db=Depends(get_db)):
    scope = [ShopSavedSearch.tenant_id == auth.tenant_id,
             ShopSavedSearch.user_id == auth.user_id]
    total = await db.scalar(select(func.count(ShopSavedSearch.id)).where(*scope)) or 0
    rows = (await db.scalars(select(ShopSavedSearch).where(*scope).order_by(
        ShopSavedSearch.updated_at.desc(), ShopSavedSearch.id.desc()).offset(
            (page - 1) * page_size).limit(page_size))).all()
    return {"saved_searches": [_saved_search_public(row) for row in rows],
            "total": total, "page": page, "page_size": page_size,
            "has_more": page * page_size < total}


@router.post("/saved-searches")
async def save_search(body: SavedSearchIn,
                      auth: AuthContext = Depends(get_auth),
                      db=Depends(get_db)):
    canonical = normalize_saved_search(body.search)
    scope = [ShopSavedSearch.tenant_id == auth.tenant_id,
             ShopSavedSearch.user_id == auth.user_id,
             ShopSavedSearch.search_key == canonical]
    row = await db.scalar(select(ShopSavedSearch).where(*scope))
    if row:
        row.query = body.query.strip()
        row.search = canonical
        row.updated_at = datetime.utcnow()
        await db.commit()
        return {"saved_search": _saved_search_public(row)}
    row = ShopSavedSearch(tenant_id=auth.tenant_id, user_id=auth.user_id,
                          query=body.query.strip(), search=canonical,
                          search_key=canonical)
    db.add(row)
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        row = await db.scalar(select(ShopSavedSearch).where(*scope))
        if not row:
            raise HTTPException(409, "saved search could not be saved") from None
    return {"saved_search": _saved_search_public(row)}


@router.patch("/saved-searches/{saved_search_id}")
async def rename_saved_search(saved_search_id: str, body: SavedSearchRenameIn,
                              auth: AuthContext = Depends(get_auth),
                              db=Depends(get_db)):
    row = await db.scalar(select(ShopSavedSearch).where(
        ShopSavedSearch.id == saved_search_id,
        ShopSavedSearch.tenant_id == auth.tenant_id,
        ShopSavedSearch.user_id == auth.user_id))
    if not row:
        raise HTTPException(404, "saved search not found")
    row.query = body.query.strip()
    row.updated_at = datetime.utcnow()
    await db.commit()
    return {"saved_search": _saved_search_public(row)}


@router.delete("/saved-searches/{saved_search_id}")
async def delete_saved_search(saved_search_id: str,
                              auth: AuthContext = Depends(get_auth),
                              db=Depends(get_db)):
    row = await db.scalar(select(ShopSavedSearch).where(
        ShopSavedSearch.id == saved_search_id,
        ShopSavedSearch.tenant_id == auth.tenant_id,
        ShopSavedSearch.user_id == auth.user_id))
    if row:
        await db.delete(row)
        await db.commit()
    return {"ok": True}


async def _buyer_wishlist_rows(db, auth: AuthContext, product_id: str | None = None,
                               *, tenant_id: str | None = None):
    """Seller-owned rows span tenants. Only read keys belonging to the verified buyer."""
    stmt = select(ShopWishlistItem.tenant_id, ShopWishlistItem.product_id).where(
        ShopWishlistItem.user_id == auth.user_id
    ).order_by(ShopWishlistItem.created_at.desc(), ShopWishlistItem.id.desc())
    if product_id is not None:
        stmt = stmt.where(ShopWishlistItem.product_id == product_id)
    if tenant_id is not None:
        async with _catalog_tenant_scope(db, tenant_id):
            return (await db.execute(stmt.where(ShopWishlistItem.tenant_id == tenant_id))).all()
    if db.get_bind().dialect.name != "postgresql":
        return (await db.execute(stmt)).all()

    # As for buyer reviews, the service context is local to this single read.
    # Never flush pending changes or fetch public product data under this grant.
    previous = await db.scalar(text("SELECT current_setting('app.is_service', true)")) or ""
    await db.execute(text("SELECT set_config('app.is_service', 'true', true)"))
    try:
        rows = (await db.execute(stmt.execution_options(autoflush=False))).all()
    except BaseException:
        await db.rollback()
        raise
    await db.execute(text("SELECT set_config('app.is_service', :value, true)"),
                     {"value": previous})
    return rows


def _wishlist_available(ids: list[str], sellers: dict):
    return select(Product).where(
        Product.id.in_(ids), Product.tenant_id.in_(sellers), Product.active.is_(True))


async def _wishlist_cards(db, ids: list[str], lang: str, sellers: dict | None = None) -> list[dict]:
    """Public card lookup by global product IDs only. No slug or default-store fallback."""
    if not ids:
        return []
    if sellers is None:
        sellers = await _catalog_sellers(db)
    if not sellers:
        return []
    async with public_catalog_scope(db, sellers):
        products = {p.id: p for p in (await db.scalars(_wishlist_available(ids, sellers))).all()}
        variants = await _load_variants(db, list(products))
        ratings = await _rating_summary(db, list(products))
        cards = []
        for product_id in ids:
            p = products.get(product_id)
            if not p:
                continue
            card = _product_public(p, variants.get(p.id, []), ratings.get(p.id), lang,
                                   has_variants=p.id in variants)
            seller = sellers[p.tenant_id]
            card["seller"] = {
                "tenant_id": p.tenant_id,
                "store_slug": seller["store_slug"],
                "store_name": _localized(seller.get("store_names"), lang, seller.get("store_name", "")),
            }
            cards.append(card)
        return cards


@router.post("/wishlist/products")
async def wishlist_products(req: WishlistProductsIn, lang: str | None = None,
                            request: Request = None, db=Depends(get_db), shop: ShopSelector = None):
    """Guests supply their own local IDs. Never look up or disclose saved entries."""
    ids = list(dict.fromkeys(req.product_ids))
    sellers = await _catalog_sellers(db, shop) if shop is not None else None
    return {"products": await _wishlist_cards(db, ids, _resolve_lang(request, lang), sellers)}


@router.get("/wishlist")
async def list_wishlist(shop: ShopSelector = None,
                        lang: str | None = None,
                        auth: AuthContext = Depends(get_auth),
                        request: Request = None, db=Depends(get_db)):
    """Keep the buyer's saved IDs even if a product or store is temporarily unavailable."""
    sellers = await _catalog_sellers(db, shop) if shop is not None else None
    tenant = next(iter(sellers)) if sellers is not None else None
    rows = await _buyer_wishlist_rows(db, auth, tenant_id=tenant)
    ids = list(dict.fromkeys(row.product_id for row in rows))
    cards = await _wishlist_cards(db, ids, _resolve_lang(request, lang), sellers)
    return {"user_id": auth.user_id, "product_ids": ids, "products": cards}


async def _wishlist_write_tenant(db, tenant_id: str):
    # Only the public product lookup or the buyer's own saved row supplies this ID.
    # Transaction-local binding reverts on commit or rollback before connection reuse.
    if db.get_bind().dialect.name == "postgresql":
        await db.execute(text("SELECT set_config('app.tenant_id', :tenant, true)"),
                         {"tenant": tenant_id})


@router.post("/wishlist")
async def add_to_wishlist(req: WishlistIn,
                          auth: AuthContext = Depends(get_auth),
                          db=Depends(get_db), shop: ShopSelector = None):
    """Resolve an active public product before inserting into its seller's tenant."""
    sellers = await _catalog_sellers(db, shop)
    if not sellers:
        raise HTTPException(404, "product not found")
    async with public_catalog_scope(db, sellers):
        tenant_id = await db.scalar(_wishlist_available([req.product_id], sellers)
                                    .with_only_columns(Product.tenant_id))
    if not tenant_id:
        raise HTTPException(404, "product not found")
    await _wishlist_write_tenant(db, tenant_id)
    if db.get_bind().dialect.name == "sqlite":
        from sqlalchemy.dialects.sqlite import insert
    else:
        from sqlalchemy.dialects.postgresql import insert
    await db.execute(insert(ShopWishlistItem).values(
        tenant_id=tenant_id, user_id=auth.user_id, product_id=req.product_id,
    ).on_conflict_do_nothing(index_elements=["tenant_id", "user_id", "product_id"]))
    await db.commit()
    return {"ok": True}


@router.delete("/wishlist/{product_id}")
async def remove_from_wishlist(product_id: WishlistProductId,
                               auth: AuthContext = Depends(get_auth),
                               db=Depends(get_db), shop: ShopSelector = None):
    """Allow buyers to remove their own saved IDs even after delisting."""
    tenant = next(iter(await _catalog_sellers(db, shop))) if shop is not None else None
    rows = await _buyer_wishlist_rows(db, auth, product_id, tenant_id=tenant)
    for row in rows:
        await _wishlist_write_tenant(db, row.tenant_id)
        await db.execute(delete(ShopWishlistItem).where(
            ShopWishlistItem.tenant_id == row.tenant_id,
            ShopWishlistItem.user_id == auth.user_id,
            ShopWishlistItem.product_id == product_id))
    if rows:
        await db.commit()
    return {"ok": True}


# ---------- 商品图片（公开访问） ----------
@router.get("/images/{image_id}")
async def get_shop_image(image_id: str, request: Request, db=Depends(get_db)):
    """商品图片免登录访问，供商品卡片/详情直接引用。

    图片内容按 ID 不可变（重新上传即新 ID），长缓存 + ETag；
    命中 If-None-Match 直接 304，不读 DB 大字段。"""
    etag = f'"{image_id}"'
    cache = {"Cache-Control": "public, max-age=31536000, immutable",
             "ETag": etag}
    if request.headers.get("if-none-match") == etag:
        return Response(status_code=304, headers=cache)
    img = await db.get(ShopImage, image_id)
    if not img or not img.data:
        raise HTTPException(404, "image not found")
    return Response(content=img.data, media_type=img.mime, headers=cache)


# ---------- 平台内容（免登录只读） ----------
@router.get("/content")
async def list_content(type: str | None = Query(None),
                       lang: str | None = Query(None),
                       request: Request = None,
                       db=Depends(get_db)):
    """平台内容实体（免登录）：banner / announcement / cms_page。

    只返回 active 且在生效窗口内的内容；titles/bodies 按 lang 本地化。
    结果缓存 60s（`ctn:{type}:{lang}`），管理端写路径失效。
    """
    from MAPstore.backend.domain.catalog_models import PlatformContent
    shop_id = await resolve_shop_id(db, None)
    lng = _resolve_lang(request, lang)
    key = f"ctn:{type or '*'}:{lng}"

    async def _load():
        now_dt = datetime.utcnow()
        q = select(PlatformContent).where(
            PlatformContent.tenant_id == shop_id,
            PlatformContent.active.is_(True),
            or_(PlatformContent.start_at.is_(None),
                PlatformContent.start_at <= now_dt),
            or_(PlatformContent.end_at.is_(None),
                PlatformContent.end_at >= now_dt))
        if type:
            q = q.where(PlatformContent.content_type == type)
        rows = (await db.scalars(q.order_by(
            PlatformContent.sort_order,
            PlatformContent.created_at.desc()))).all()
        out = []
        for c in rows:
            titles = getattr(c, "titles", None) or {}
            bodies = getattr(c, "bodies", None) or {}
            out.append({
                "id": c.id, "content_type": c.content_type,
                "handle": c.handle,
                "title": _localized(titles, lng, ""),
                "body": _localized(bodies, lng, ""),
                "image_url": c.image_url, "link_url": c.link_url,
                "sort_order": c.sort_order,
            })
        return {"items": out}

    return await _cached(key, _CACHE_TTL, _load)


class SaleReviewIn(BaseModel):
    tenant_id: str
    approved: bool
    note: str = Field(min_length=1, max_length=2000)


@router.post('/catalog-admin/products/{product_id}/sale-review')
async def review_product_sale(product_id: str, req: SaleReviewIn,
                              auth: AuthContext = Depends(get_auth), db=Depends(get_db)):
    if not auth.is_platform_admin:
        raise HTTPException(403, 'platform reviewer required')
    from datetime import datetime, timezone
    from MAPstore.services.sale_policy import review_digest, validate_sale_policy
    from MAPstore.services.shop_catalog.internal_api import _product_validation_snapshot
    await set_tenant_context(db, req.tenant_id)
    product = await db.scalar(select(Product).where(Product.id == product_id,
        Product.tenant_id == req.tenant_id).with_for_update())
    if product is None:
        raise HTTPException(404, 'product not found')
    snapshot = _product_validation_snapshot(product)
    review = {'status': 'approved' if req.approved else 'rejected',
              'digest': review_digest(snapshot), 'reviewer_id': auth.user_id,
              'reviewed_at': datetime.now(timezone.utc).isoformat(), 'note': req.note}
    if req.approved:
        validate_sale_policy({**snapshot, 'sale_review': review}, publishing=True)
        from MAPstore.runtime.erp_storefront_client import (
            commerce_erp_storefront_client as erp_storefront_client)
        for cert in product.certifications or []:
            if cert.get('document_key'):
                verified = await erp_storefront_client.verify_document(tenant_id=product.tenant_id, key=cert['document_key'])
                if verified['sha256'] != cert.get('document_sha256') or not verified['bytes']:
                    raise HTTPException(422, 'supporting document integrity mismatch')
    previous = product.sale_review or {}
    history = list(previous.get("history") or [])
    if previous.get("reviewed_at"):
        history.append({k:v for k,v in previous.items() if k != "history"})
    review["history"] = history[-100:]
    product.sale_review = review
    if not req.approved:
        product.active = False
    await db.commit()
    return {'review': review}


@router.get('/catalog-admin/sale-reviews')
async def sale_review_queue(auth: AuthContext = Depends(get_auth), db=Depends(get_db),
                           offset: int = Query(0, ge=0), limit: int = Query(50, ge=1, le=100)):
    if not auth.is_platform_admin:
        raise HTTPException(403, 'platform reviewer required')
    from MAPstore.services.sale_policy import public_sale_policy
    await set_service_context(db)
    rows = (await db.scalars(select(Product).where(
        Product.sale_review['status'].as_string().in_(['pending', 'rejected', 'approved']))
        .order_by(Product.created_at.desc(), Product.id).offset(offset).limit(limit + 1))).all()
    return {'has_more': len(rows) > limit, 'items': [{
        'id': p.id, 'tenant_id': p.tenant_id, 'name': p.name, 'active': p.active,
        'sale_policy': public_sale_policy(p.sale_policy), 'review': p.sale_review,
        'certifications': p.certifications or []} for p in rows[:limit]]}
