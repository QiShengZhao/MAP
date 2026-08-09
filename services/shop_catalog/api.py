"""shop-catalog 微服务 —— 商品目录（分类 / 商品 / 规格 / 评价 / 图片）。

独立 FastAPI 应用，对外提供 /v1/shop/* 下的商品浏览能力。
"""
import logging
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import func, select, update

from app.api.deps import AuthContext, get_auth
from app.config import settings
from app.domain.models import (
    Product, ProductReview, ProductVariant, ShopCategory, ShopImage,
)
from app.infra.db import get_db_for
from app.infra.db_bindings import CATALOG
from app.infra.service_client import order_client, platform_client
from services.shop_common import (
    _load_products, _load_variants, _orders_page_url, _variant_label,
    _variant_price, _variant_public, _variant_weight, platform_tenant_id,
    resolve_shop_id, _resolve_variant, resolve_product_pricing,
)

# 本服务只连自己的逻辑库；跨库数据一律走 RPC，不再直接 select 别人的表
get_db = get_db_for(CATALOG)

log = logging.getLogger("api.shop.catalog")
router = APIRouter(prefix="/v1/shop", tags=["shop-catalog"])


# ---------- 浏览（免登录） ----------
@router.get("/categories")
async def list_categories(shop: str | None = Query(None),
                          db=Depends(get_db)):
    """分类树（免登录）：一级分类带 children，用于门面导航。
    shop 传店铺 slug 或租户 id；缺省为平台默认店铺。"""
    shop_id = await resolve_shop_id(db, shop)
    rows = (await db.scalars(select(ShopCategory).where(
        ShopCategory.tenant_id == shop_id, ShopCategory.active.is_(True))
        .order_by(ShopCategory.sort_order, ShopCategory.name))).all()
    counts = dict((await db.execute(
        select(Product.category_id, func.count()).where(
            Product.tenant_id == shop_id, Product.active.is_(True))
        .group_by(Product.category_id))).all())

    def node(c):
        return {"id": c.id, "slug": c.slug, "name": c.name,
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






@router.get("/products")
async def list_products(category: str | None = Query(None),
                        shop: str | None = Query(None),
                        lang: str | None = Query(None),
                        page: int = Query(1, ge=1),
                        page_size: int = Query(200, ge=1, le=500),
                        country: str | None = Query(None),
                        zone_id: str | None = Query(None),
                        request: Request = None,
                        db=Depends(get_db)):
    """商品列表；category 可传分类 id 或 slug，含其下子分类的商品。
    shop 传店铺 slug 或租户 id（缺省平台默认店铺）；平台店铺也可显式
    传 'platform'。lang 传语种码（如 ja/zh-CN）时返回对应语言名称/描述，
    缺失回落英文。country / zone_id 用于返回对应市场币种与折算价。
    page/page_size 分页（默认 200 兼容门面一次性拉取）。"""
    shop_id = await resolve_shop_id(db, shop)
    q = select(Product).where(Product.tenant_id == shop_id,
                              Product.active.is_(True))
    if category:
        ids = await _category_subtree_ids(db, shop_id, category)
        if not ids:
            return {"products": [], "total": 0, "page": page, "page_size": page_size}
        q = q.where(Product.category_id.in_(ids))
    total = await db.scalar(select(func.count()).select_from(q.subquery()))
    rows = (await db.scalars(q.order_by(Product.created_at.desc())
                             .offset((page - 1) * page_size)
                             .limit(page_size))).all()
    variants = await _load_variants(db, [p.id for p in rows])
    ratings = await _rating_summary(db, [p.id for p in rows])
    lng = _resolve_lang(request, lang)
    out = []
    for p in rows:
        vs = variants.get(p.id, [])
        pricing = None
        if country or zone_id:
            pricing = await resolve_product_pricing(
                db, p, vs, country=country, zone_id=zone_id)
        out.append(_product_public(p, vs, ratings.get(p.id), lng, pricing))
    return {"products": out, "total": total, "page": page,
            "page_size": page_size}


def _resolve_lang(request: Request, lang: str | None = None) -> str:
    """确定请求语言：优先 ?lang=，其次 Accept-Language 首个标签。"""
    if lang and lang.strip():
        return lang.strip()
    header = (request.headers.get("accept-language", "")
              if request is not None else "")
    return header.split(",")[0].split(";")[0].strip()






def _localized(d: dict | None, lang: str, fallback: str) -> str:
    """JSONB 多语言查找：精确 locale → 主语言 → en → 原值。"""
    if not lang or not isinstance(d, dict) or not d:
        return fallback
    for cand in (lang, lang.split("-")[0], "en"):
        v = d.get(cand)
        if v:
            return v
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
               func.count()).where(
            ProductReview.product_id.in_(product_ids),
            ProductReview.status == "published")
        .group_by(ProductReview.product_id))).all()
    return {pid: {"average": round(float(avg or 0), 2), "count": int(cnt)}
            for pid, avg, cnt in rows}






def _product_public(p: Product, variants: list, rating: dict | None = None,
                   lang: str = "", pricing: dict | None = None) -> dict:
    """商品公开视图；有规格时价格取最低价、库存取各 SKU 之和。
    lang 非空时名称/描述按 names/descriptions 本地化，缺失回落主档。"""
    stock = sum(v.stock for v in variants) if variants else p.stock
    if pricing:
        return {
            "id": p.id,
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
            "stock": stock, "in_stock": stock > 0,
            "weight_g": p.weight_g,
            "category_id": getattr(p, "category_id", "") or "",
            "option_names": getattr(p, "option_names", None) or [],
            "variants": pricing.get("variants") or [
                _variant_public(p, v) for v in variants],
            "rating": rating or {"average": 0, "count": 0},
        }
    prices = [_variant_price(p, v) for v in variants] or [p.price_cents]
    return {
        "id": p.id,
        "name": _localized(getattr(p, "names", None), lang, p.name),
        "description": _localized(getattr(p, "descriptions", None), lang,
                                  p.description or ""),
        "image_url": p.image_url,
        "price_cents": min(prices),
        "price_from": bool(variants) and len(set(prices)) > 1,
        "currency": p.currency, "stock": stock, "in_stock": stock > 0,
        "pricing_source": "base",
        "zone_id": None,
        "weight_g": p.weight_g,
        "category_id": getattr(p, "category_id", "") or "",
        "option_names": getattr(p, "option_names", None) or [],
        "variants": [_variant_public(p, v) for v in variants],
        "rating": rating or {"average": 0, "count": 0},
    }


@router.get("/products/{product_id}")
async def product_detail(product_id: str, lang: str | None = Query(None),
                         shop: str | None = Query(None),
                         country: str | None = Query(None),
                         zone_id: str | None = Query(None),
                         request: Request = None, db=Depends(get_db)):
    """单品详情（免登录）：供商品详情页与分享链接使用。
    shop 传店铺 slug 或租户 id（缺省平台默认店铺）；商品必须属于该店铺。
    lang 传语种码时返回对应语言名称/描述，缺失回落英文；
    country / zone_id 用于返回对应市场币种与折算价。"""
    shop_id = await resolve_shop_id(db, shop)
    p = await db.get(Product, product_id)
    if not p or p.tenant_id != shop_id or not p.active:
        raise HTTPException(404, "product not found")
    variants = (await _load_variants(db, [p.id])).get(p.id, [])
    rating = (await _rating_summary(db, [p.id])).get(p.id)
    pricing = await resolve_product_pricing(
        db, p, variants, country=country, zone_id=zone_id)
    return _product_public(p, variants, rating, _resolve_lang(request, lang),
                           pricing)


# ---------- 商家店铺（Shopify 式多商家：买家逛店铺入口） ----------
@router.get("/shops")
async def list_shops(db=Depends(get_db)):
    """店铺列表（免登录）：营业中的商家店铺，含在售商品数。"""
    shops = await platform_client.list_active_seller_shops(db)
    tids = [s["tenant_id"] for s in shops if s.get("tenant_id")]
    counts: dict[str, int] = {}
    if tids:
        counts = dict((await db.execute(
            select(Product.tenant_id, func.count()).where(
                Product.tenant_id.in_(tids), Product.active.is_(True))
            .group_by(Product.tenant_id))).all())
    for s in shops:
        s["product_count"] = int(counts.get(s["tenant_id"], 0))
    return {"shops": shops}


@router.get("/shops/{slug}")
async def shop_detail(slug: str, db=Depends(get_db)):
    """店铺详情（免登录）：名称/logo/描述/在售商品数。"""
    data = await platform_client.seller_shop_by_slug(slug, db)
    if not data.get("exists") or data.get("status") != "active":
        raise HTTPException(404, "shop not found")
    tid = data["tenant_id"]
    data["product_count"] = int(await db.scalar(
        select(func.count()).select_from(Product).where(
            Product.tenant_id == tid, Product.active.is_(True))) or 0)
    return {"shop": data}


# ---------- 商品评价 ----------






# ---------- 商品评价 ----------
class ReviewIn(BaseModel):
    order_item_id: str
    rating: int = Field(..., ge=1, le=5)
    title: str = Field("", max_length=128)
    body: str = Field("", max_length=2000)
    display_name: str = Field("", max_length=64)






def _review_public(r: ProductReview) -> dict:
    return {"id": r.id, "rating": r.rating, "title": r.title, "body": r.body,
            "display_name": r.display_name or "Anonymous",
            "variant_sku": r.variant_sku, "reply": r.reply,
            "created_at": r.created_at.isoformat()}






@router.get("/products/{product_id}/reviews")
async def list_product_reviews(product_id: str, limit: int = Query(50, le=200),
                               db=Depends(get_db)):
    """商品评价列表（免登录）：只返回审核通过的。"""
    rows = (await db.scalars(select(ProductReview).where(
        ProductReview.product_id == product_id,
        ProductReview.status == "published")
        .order_by(ProductReview.created_at.desc()).limit(limit))).all()
    summary = (await _rating_summary(db, [product_id])).get(
        product_id, {"average": 0, "count": 0})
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
    done = {r.order_item_id for r in (await db.scalars(select(ProductReview)
            .where(ProductReview.user_id == auth.user_id))).all()}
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
    dup = await db.scalar(select(ProductReview).where(
        ProductReview.order_item_id == req.order_item_id))
    if dup:
        raise HTTPException(409, "this item has already been reviewed")
    user = await platform_client.user_brief(auth.user_id, db=db)
    name = req.display_name.strip() or user["email"].split("@")[0]
    review = ProductReview(
        tenant_id=auth.tenant_id, product_id=item["product_id"],
        variant_sku=item["variant_sku"],
        user_id=auth.user_id, order_id=item["order_id"],
        order_item_id=req.order_item_id,
        rating=req.rating, title=req.title.strip(), body=req.body.strip(),
        display_name=name)
    db.add(review)
    await db.commit()
    return {"ok": True, "review_id": review.id, "status": review.status}






@router.get("/my-reviews")
async def my_reviews(auth: AuthContext = Depends(get_auth), db=Depends(get_db)):
    rows = (await db.scalars(select(ProductReview).where(
        ProductReview.user_id == auth.user_id)
        .order_by(ProductReview.created_at.desc()))).all()
    return {"reviews": [{**_review_public(r), "status": r.status,
                         "product_id": r.product_id} for r in rows]}


# ---------- 退货（RMA） ----------




# ---------- 商品图片（公开访问） ----------




# ---------- 退货（RMA） ----------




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
