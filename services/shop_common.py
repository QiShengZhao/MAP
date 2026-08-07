"""商城共享辅助函数（catalog / order 微服务共用）。"""
import hashlib
from datetime import datetime

from fastapi import HTTPException
from sqlalchemy import select

from app.config import settings
from app.domain.models import (
    Product, ProductVariant, ShippingZone, ShopCoupon, TaxRule, Tenant,
    PLATFORM_TENANT_SLUG,
)
from app.infra.db import get_db







async def platform_tenant_id(db) -> str:
    t = await db.scalar(select(Tenant).where(Tenant.slug == PLATFORM_TENANT_SLUG))
    return t.id if t else await ensure_platform_tenant(db)






async def ensure_platform_tenant(db) -> str:
    """平台自营租户惰性创建（首次管理端操作或种子缺失时兜底）。"""
    db.add(Tenant(name="平台自营", slug=PLATFORM_TENANT_SLUG,
                  plan="enterprise"))
    try:
        await db.commit()
    except Exception:
        await db.rollback()
    t = await db.scalar(select(Tenant).where(
        Tenant.slug == PLATFORM_TENANT_SLUG))
    if not t:
        raise HTTPException(503, "platform tenant not ready")
    return t.id






def _quote_fee(zone: ShippingZone, qty: int, weight_g: int = 0) -> int:
    """运费公式：首件 base + (件数-1) × 加件费 + 超出免重部分的计重费。

    计重段仅在分区配置了 per_kg_fee_cents 时启用；不足 1kg 按比例进位到分，
    使一个杯子与一台显示器不再收同样的跨境运费。
    """
    fee = zone.base_fee_cents + max(qty - 1, 0) * zone.addl_item_fee_cents
    rate = getattr(zone, "per_kg_fee_cents", 0) or 0
    if rate > 0:
        billable = max(0, (weight_g or 0) - (getattr(zone, "free_weight_g", 0) or 0))
        if billable > 0:
            fee += -(-billable * rate // 1000)  # 向上取整到分
    return fee






def _total_weight(lines) -> int:
    """订单行总重量（克）。

    兼容两种行结构：[(Product, qty)] 与带规格的 [(Product, Variant|None, qty)]；
    有规格且规格自带重量时按规格算（同款不同尺码重量可能差很多）。
    """
    total = 0
    for line in lines:
        if len(line) == 3:
            product, variant, n = line
            total += _variant_weight(product, variant) * n
        else:
            product, n = line
            total += (getattr(product, "weight_g", 0) or 0) * n
    return total






def _orders_page_url() -> str:
    """支付成功回跳地址：配置了独立站门面则回子域，否则回客户端订单页。"""
    base = settings.SHOP_PUBLIC_URL.strip().rstrip("/")
    if base:
        return f"{base}/#/orders"
    return f"{settings.BILLING_PUBLIC_URL}/desktop/#/orders"






def _match_zone(zones: list, product: Product, cc: str) -> ShippingZone | None:
    """按商品所属分区匹配国家；商品未绑定分区时在全部分区里找。"""
    for z in zones:
        if product.zone_id and z.id != product.zone_id:
            continue
        if z.tenant_id != product.tenant_id:
            continue
        if cc in [c.upper() for c in (z.countries or [])]:
            return z
    return None






async def _resolve_zone_for_products(db, products: list, country: str
                                     ) -> ShippingZone | None:
    """多商品合并下单的分区判定：

    每个商品都必须能配送到目标国家；绑定分区的商品必须同属一个分区，
    未绑定分区的商品跟随绑定分区；全部未绑定时取首个商品的匹配分区。"""
    if not products:
        return None
    cc = (country or "").strip().upper()
    zones = (await db.scalars(select(ShippingZone).where(
        ShippingZone.tenant_id.in_({p.tenant_id for p in products})))).all()
    zone: ShippingZone | None = None
    bound_id: str | None = None
    for p in products:
        z = _match_zone(zones, p, cc)
        if not z:
            return None
        if p.zone_id:
            if bound_id and bound_id != p.zone_id:
                return None  # 绑定分区冲突
            bound_id = p.zone_id
            zone = z
        elif zone is None:
            zone = z
    return zone






async def _resolve_tax_rule(db, tenant_id: str, country: str):
    """按目的国取税规；没有专属规则时回落到兜底规则（country=""）。"""
    cc = (country or "").strip().upper()
    rows = (await db.scalars(select(TaxRule).where(
        TaxRule.tenant_id == tenant_id, TaxRule.active.is_(True),
        TaxRule.country.in_([cc, ""])))).all()
    exact = next((r for r in rows if (r.country or "").upper() == cc), None)
    return exact or next((r for r in rows if not r.country), None)






def _order_collected_tax(order) -> int:
    """订单实际代收的税费（超出"商品+运费−折扣"的部分）。

    直接用 tax_cents + duty_cents 会出错：含税报价下税额已在商品价里、
    DDU 下税费根本不代收，两种情况都不该再向买家收一次。
    从订单总额反推可同时覆盖这三种模式。
    """
    base = (order.subtotal_cents + order.shipping_fee_cents
            - order.discount_cents)
    return max(0, order.total_cents - base)






def _hash_token(token: str) -> str:
    """访客查询令牌只存哈希：库被读走也无法反推出可用令牌。"""
    return hashlib.sha256(token.encode()).hexdigest() if token else ""






async def _load_products(db, ids: list[str]) -> dict[str, Product]:
    """按 ID 批量加载商品，返回 {id: Product}。"""
    if not ids:
        return {}
    rows = (await db.scalars(select(Product).where(
        Product.id.in_(ids)))).all()
    return {p.id: p for p in rows}


# ---------- 商品规格（SKU） ----------




# ---------- 商品规格（SKU） ----------




# ---------- 商品规格（SKU） ----------




# ---------- 商品规格（SKU） ----------
def _variant_label(variant) -> str:
    """把规格组合渲染成可读文案，如 "Size: M / Color: Black"。"""
    opts = getattr(variant, "options", None) or {}
    if not isinstance(opts, dict):
        return ""
    return " / ".join(f"{k}: {v}" for k, v in opts.items() if v not in (None, ""))






def _variant_price(product, variant) -> int:
    """规格价，0 表示继承主档。"""
    if variant is not None and (getattr(variant, "price_cents", 0) or 0) > 0:
        return variant.price_cents
    return product.price_cents






def _variant_weight(product, variant) -> int:
    if variant is not None and (getattr(variant, "weight_g", 0) or 0) > 0:
        return variant.weight_g
    return getattr(product, "weight_g", 0) or 0






def _variant_public(product, v) -> dict:
    return {"id": v.id, "sku": v.sku, "options": v.options or {},
            "label": _variant_label(v),
            "price_cents": _variant_price(product, v),
            "stock": v.stock, "in_stock": v.stock > 0,
            "weight_g": _variant_weight(product, v),
            "image_url": v.image_url or product.image_url}






async def _load_variants(db, product_ids: list[str]) -> dict[str, list]:
    """批量加载在售规格，按 {product_id: [variant...]} 归组并排序。"""
    if not product_ids:
        return {}
    rows = (await db.scalars(select(ProductVariant).where(
        ProductVariant.product_id.in_(product_ids),
        ProductVariant.active.is_(True))
        .order_by(ProductVariant.sort_order, ProductVariant.sku))).all()
    out: dict[str, list] = {}
    for v in rows:
        out.setdefault(v.product_id, []).append(v)
    return out






async def _resolve_variant(db, product, variant_id: str | None):
    """校验并返回订单行使用的规格。

    有规格的商品必须指定 variant_id（否则无法确定扣哪个 SKU 的库存），
    无规格商品不允许传 variant_id（避免脏数据混入订单）。
    """
    has_variants = bool((await _load_variants(db, [product.id])).get(product.id))
    vid = (variant_id or "").strip()
    if not has_variants:
        if vid:
            raise HTTPException(400, f"product has no variants: {product.name}")
        return None
    if not vid:
        raise HTTPException(400, f"variant required for: {product.name}")
    v = await db.get(ProductVariant, vid)
    if not v or v.product_id != product.id or not v.active:
        raise HTTPException(404, f"variant not found: {vid}")
    return v


# ---------- 优惠券 ----------




# ---------- 优惠券 ----------




# ---------- 优惠券 ----------




# ---------- 优惠券 ----------
def _stripe_items_with_discount(rows: list, discount_cents: int) -> list:
    """构造 Stripe 行项目；折扣按比例分摊到单价（Stripe 不允许负数行）。

    rows: [(name, unit_price_cents, qty)]；多件展开为独立行避免除不尽。
    """
    if discount_cents <= 0:
        return [{"name": nm, "unit_amount": up, "quantity": q}
                for nm, up, q in rows]
    subtotal = sum(up * q for _, up, q in rows)
    items, remaining = [], discount_cents
    for i, (nm, up, q) in enumerate(rows):
        line_total = up * q
        cut = remaining if i == len(rows) - 1 \
            else line_total * discount_cents // subtotal
        cut = max(0, min(cut, line_total, remaining))
        remaining -= cut
        base, extra = divmod(cut, q)
        for j in range(q):
            items.append({"name": nm,
                          "unit_amount": up - base - (1 if j < extra else 0),
                          "quantity": 1})
    return items






def _coupon_discount(coupon: ShopCoupon, subtotal_cents: int) -> int:
    if coupon.kind == "percent":
        return subtotal_cents * coupon.value // 100
    return coupon.value  # 超出小计由调用方拒绝下单






async def _validate_coupon(db, code: str, subtotal_cents: int):
    """返回 (coupon, discount_cents, message)；message 非空即不可用。"""
    code = (code or "").strip().upper()
    if not code:
        return None, 0, ""
    c = await db.scalar(select(ShopCoupon).where(ShopCoupon.code == code))
    if not c or not c.active:
        return None, 0, "优惠券不存在或已停用"
    if c.expires_at and c.expires_at < datetime.utcnow():
        return None, 0, "优惠券已过期"
    if c.max_uses and c.used_count >= c.max_uses:
        return None, 0, "优惠券已被领完"
    if subtotal_cents < c.min_subtotal_cents:
        return None, 0, (f"需满 {_money_str(c.min_subtotal_cents)} 才可使用")
    return c, _coupon_discount(c, subtotal_cents), ""






def _money_str(cents: int) -> str:
    return f"{cents / 100:.2f}"
