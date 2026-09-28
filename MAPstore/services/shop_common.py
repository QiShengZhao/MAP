"""商城共享辅助函数（catalog / order 微服务共用）。

垂直分库后本模块归 order 域核算（tests/test_db_boundaries.py）：
商品 / 平台租户数据一律经 service_client 获取，不再直接 select 外域表。
"""
from __future__ import annotations
import hashlib
from datetime import datetime

from fastapi import HTTPException
from sqlalchemy import select

from MAPstore.core.config import settings
from MAPstore.core.database import set_tenant_context
# Product/ProductVariant 是 catalog 域的表——报价/定价行还在直查（见
# tests/test_db_boundaries.py 白名单），拆完 order→catalog RPC 后移除
from MAPstore.backend.domain.commerce_order_models import ShippingZone, ShopCoupon, TaxRule
from MAPstore.runtime.commerce_authority_client import commerce_authority_client as platform_client
from MAPstore.runtime.catalog_client import CommerceCatalogClient as CatalogClient, catalog_client
from MAPstore.runtime.order_client import order_client

async def platform_tenant_id(db) -> str:
    """平台自营租户 id（platform 域数据，经客户端取；不存在则惰性创建）。

    平台租户在启动 bootstrap 时创建且不会消失，结果缓存 300s：
    Neon 跨洋查询单次可达数秒，而该值在商品列表等热路径上被反复解析。
    """
    return await _cached_id("ptid", lambda: platform_client.platform_tenant_id(db))


async def ensure_platform_shop(db) -> str:
    """平台默认店铺（惰性创建）：平台自营 = 第一个卖家（抽成 0）。

    首次创建即 commit 持久化（幂等）；后续调用直接返回已有店铺。
    """
    shop = await platform_client.ensure_platform_shop(db=db)
    return shop["id"]


async def resolve_shop_id(db, shop: str | None) -> str:
    """解析 shop 参数 → 卖家租户 id（仅 active 店铺可见/可购）。

    - 空 / platform / self → 平台默认店铺（行为与历史一致）
    - 36 位 UUID → 直接按租户 id 匹配 active 店铺
    - 其它 → 按店铺 slug 匹配 active 店铺

    结果按 shop 参数缓存 300s：Neon 跨洋查询单次可达数秒，而该值在
    商品列表/详情/分类等热路径上每个请求都先解析。
    """
    async def _bind(tenant_id: str | None) -> str | None:
        # Public storefront starts with an empty RLS tenant. Once the platform
        # resolver identifies the requested shop, bind that tenant on the
        # *same* Catalog/Order session before any business query runs.
        if tenant_id:
            await set_tenant_context(db, tenant_id)
        return tenant_id

    key = (shop or "").strip()
    if not key or key.lower() in ("platform", "self"):
        async def _load():
            await ensure_platform_shop(db)   # 惰性建平台默认店铺（幂等）
            return await platform_tenant_id(db)
        return await _bind(await _cached_id("shopid:platform", _load))
    if len(key) == 36:
        async def _load():
            row = await platform_client.seller_shop_by_tenant(key, db=db)
            return row.get("tenant_id") if row.get("status") == "active" else None
        sid = await _cached_id(f"shopid:uuid:{key}", _load)
    else:
        async def _load():
            row = await platform_client.seller_shop_by_slug(key, db=db)
            return row.get("tenant_id") if row.get("status") == "active" else None
        sid = await _cached_id(f"shopid:slug:{key}", _load)
    if sid is None:
        raise HTTPException(404, "shop not found or inactive")
    return await _bind(sid)


# shop_id / platform_tenant_id 缓存：优先 Redis（多 worker 共享，避免轮询
# miss 触发跨洋 Neon 查询），Redis 不可用时降级进程内。TTL 300s，
# 店铺状态变更最多 5 分钟内生效。
import asyncio as _asyncio
from MAPstore.core.cache import get as _cache_get, set as _cache_set
_shopid_locks: dict[str, _asyncio.Lock] = {}
_SHOPID_TTL = 300.0


async def _cached_id(key: str, fn) -> str | None:
    full = f"shopid:{key}"
    hit = await _cache_get(full)
    if hit is not None:
        return hit
    # Collapse concurrent cold-cache storefront requests into one authority
    # lookup.  Without single-flight, the first product grid can fan dozens of
    # identical cross-region Platform RPCs out at once and make the cold start
    # slower for every caller.
    lock = _shopid_locks.setdefault(full, _asyncio.Lock())
    async with lock:
        hit = await _cache_get(full)
        if hit is not None:
            return hit
        value = await fn()
        await _cache_set(full, value, _SHOPID_TTL)
        return value


async def invalidate_shop_id_cache() -> None:
    """店铺状态变更（审核/冻结/解冻）后清除 shopid 解析缓存。

    负结果同样被缓存 300s——不清的话刚通过的店铺前台最长 5 分钟仍 404。
    """
    from MAPstore.core.cache import invalidate_prefix
    await invalidate_prefix("shopid:")
    _shopid_locks.clear()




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
    """支付成功回跳地址：使用公开商城的真实 BrowserRouter 路由。"""
    base = settings.SHOP_PUBLIC_URL.strip().rstrip("/")
    if not base:
        if settings.ENV == "production":
            raise RuntimeError(
                "SHOP_PUBLIC_URL is required for production checkout redirects")
        return f"{settings.BILLING_PUBLIC_URL.rstrip('/')}/desktop/#/orders"
    if base.endswith("/store"):
        return f"{base}/orders"
    return f"{base}/store/orders"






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






async def _load_products(db, ids: list[str]) -> dict[str, object]:
    """按 ID 批量加载商品，返回 {id: Product}。"""
    if not ids:
        return {}
    return await catalog_client.products_brief(ids, db=db)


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
    from MAPstore.services.sale_policy import policy
    cfg = policy(getattr(product, "sale_policy", None))
    stock = v.stock
    if cfg.kind in {"digital", "subscription"}:
        stock = None
    elif cfg.kind == "preorder":
        stock = max(0, cfg.preorder_capacity - int(getattr(product, "preorder_reserved", 0) or 0))
    return {"id": v.id, "sku": v.sku, "options": v.options or {},
            "label": _variant_label(v),
            "price_cents": _variant_price(product, v),
            "stock": stock, "in_stock": stock is None or stock > 0,
            "weight_g": _variant_weight(product, v),
            "image_url": v.image_url or product.image_url}






async def _load_variants(db, product_ids: list[str]) -> dict[str, list]:
    """批量加载在售规格，按 {product_id: [variant...]} 归组并排序。"""
    if not product_ids:
        return {}
    return await catalog_client.variants_brief(product_ids, db=db)






async def _resolve_variant(db, product, variant_id: str | None):
    """校验并返回订单行使用的规格。

    有规格的商品必须指定 variant_id（否则无法确定扣哪个 SKU 的库存），
    无规格商品不允许传 variant_id（避免脏数据混入订单）。
    """
    has_variants = bool(getattr(product, "has_variants", False) or (await _load_variants(db, [product.id])).get(product.id))
    vid = (variant_id or "").strip()
    if not has_variants:
        if vid:
            raise HTTPException(400, f"product has no variants: {product.name}")
        return None
    if not vid:
        raise HTTPException(400, f"variant required for: {product.name}")
    variants = (await catalog_client.variants_brief([product.id], db=db)).get(product.id, [])
    v = next((candidate for candidate in variants if candidate.id == vid), None)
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
    """Calculate the primitive coupon discount without importing shop-order."""
    if coupon.kind == "percent":
        return subtotal_cents * coupon.value // 100
    return coupon.value






async def _validate_coupon(db, code: str, subtotal_cents: int):
    """返回 (coupon, discount_cents, message)；message 非空即不可用。

    This compatibility helper intentionally handles coupon primitives only.  The
    order service's richer automatic-promotion rules live in its own engine and
    are not a dependency of the shared module.
    """
    code_n = (code or "").strip().upper()
    if not code_n:
        return None, 0, ""
    c = await db.scalar(select(ShopCoupon).where(ShopCoupon.code == code_n))
    if not c or not c.active:
        return None, 0, "优惠券不存在或已停用"
    if c.expires_at and c.expires_at < datetime.utcnow():
        return None, 0, "优惠券已过期"
    if c.max_uses and c.used_count >= c.max_uses:
        return None, 0, "优惠券已被领完"
    if subtotal_cents < c.min_subtotal_cents:
        return None, 0, f"需满 {_money_str(c.min_subtotal_cents)} 才可使用"
    return c, _coupon_discount(c, subtotal_cents), ""






def _money_str(cents: int) -> str:
    return f"{cents / 100:.2f}"


def _cents_to_usd(cents: int, currency: str, rates: dict[str, float]) -> int:
    cur = (currency or "USD").upper()
    if cur == "USD":
        return cents
    rate = rates.get(cur)
    if not rate or rate <= 0:
        return cents
    return max(1, int(round(cents * rate)))


def _usd_to_cents(usd_cents: int, currency: str, rates: dict[str, float]) -> int:
    cur = (currency or "USD").upper()
    if cur == "USD":
        return usd_cents
    rate = rates.get(cur)
    if not rate or rate <= 0:
        return usd_cents
    return max(1, int(round(usd_cents / rate)))


async def _load_fx_rates(db) -> dict[str, float]:
    return await catalog_client.fx_rates(db=db)


def to_usd_cents(amount_cents: int, rate_to_usd: float) -> int:
    """按锁定汇率把本币金额折成**整数美分**。

    折算完立即取整：``FxRate.rate_to_usd`` 是 Float，让它在资金链路里继续传递，
    每一次加总都会攒一点误差，最后对账差的那几分谁也说不清是哪来的
    （batchB-plan §7.2 的告警就是这一条）。
    """
    amount = int(amount_cents or 0)
    rate = float(rate_to_usd or 0)
    if amount == 0 or rate <= 0:
        return 0
    # 冲回流水是负数，取整必须对称——正负两侧用不同的舍入方向，一笔订单的
    # 入账与冲回就抹不平。round() 还是银行家舍入，这里统一半值进位。
    sign = -1 if amount < 0 else 1
    return sign * int((abs(amount) * rate * 2 + 1) // 2)


async def lock_order_fx(db, currency: str,
                        total_cents: int) -> tuple[float, int]:
    """下单时锁定汇率，返回 ``(汇率, 折合美分)``（B5-1）。

    锁定的意义：``fx_rates`` 更新即覆盖，而结算、对账、跨币种汇总都是事后才
    发生的。不快照的话，下单后运营改一次汇率，这笔订单的折算结论就跟着变——
    历史的账会因为今天的操作被改写。

    未配置汇率的币种返回 ``(1.0, total_cents)``，与折算前的行为一致：宁可按
    面值记，也不要拿一个猜出来的汇率去伪造精确度。
    """
    cur = (currency or "USD").upper()
    if cur == "USD":
        return 1.0, int(total_cents or 0)
    rate = (await _load_fx_rates(db)).get(cur) or 0.0
    if rate <= 0:
        return 1.0, int(total_cents or 0)
    return float(rate), to_usd_cents(total_cents, rate)


# 汇率生效期历史（record_fx_change / fx_rate_at）在
# ``MAPstore.backend.platform_services.shop_fx``：``fx_rate_history`` 属 CATALOG 域，而本
# 模块的跨库引用受 test_db_boundaries 的燃尽清单约束（只减不增）。读当前汇率
# 的 FxRate 本就在清单里，所以 lock_order_fx 留在这里。


async def resolve_market_zone(db, product: Product, *,
                              country: str | None = None,
                              zone_id: str | None = None):
    """按 zone_id 或目的国解析 Order 权威市场分区 DTO。"""
    return await order_client.market_zone(
        tenant_id=product.tenant_id,
        product_zone_id=getattr(product, "zone_id", "") or "",
        country=(country or "").strip().upper(),
        zone_id=(zone_id or "").strip(), db=db)


async def resolve_tax_rule(db, tenant_id: str, country: str | None):
    """按目的国取税规；没有专属规则时回落到兜底规则（country=""）。

    **下单侧与展示侧共用这一个入口**（B4-1）。此前只有下单侧有，展示侧全文不查
    TaxRule——于是「结算时按什么税算」和「页面上写的是什么价」由两段互不相识的
    代码决定。各写一份的下场在这一批里见过两次了（B3-6 的价内税、B5 的汇率
    历史）：不会报错，只会慢慢分叉。
    """
    return await order_client.tax_rule(
        tenant_id=tenant_id,
        country=(country or "").strip().upper(), db=db)


# 无税规（或未传目的国）时的展示口径：就是今天的行为——标价原样显示，不声称
# 任何含税信息。**不要**在这里编一个默认税率，那会让页面显示一个没人算过的数。
_NO_TAX_DISPLAY = {"net_cents": 0, "gross_cents": 0, "tax_cents": 0,
                   "tax_rate_bps": 0, "display_mode": "net",
                   "tax_included_in_price": False, "tax_collected": False,
                   "tax_kind": ""}


async def _display_tax(db, product: Product, country: str | None,
                       display_cents: int) -> dict:
    """把展示价拆成净额/含税额（B4-1）。

    **这是展示引擎，不是税率计算**：税率算法（含税倒推、de minimis、半值进位）
    在 shop_tax 里已经对了且有 19 条单测，这里只回答「拿哪个数给用户看」。

    两种报价模式的展示价含义本就不同，不能混为一谈：

    - ``price_includes_tax=True``（欧盟 B2C 法定要求）：标价**就是**含税价，
      net 要从里面倒推出来。今天页面上显示的数其实已经是含税价了，缺的只是
      「incl. VAT」这个标签——B0-1 报的就是这个合规缺口。
    - ``price_includes_tax=False``（美国习惯）：标价是净价，税在结算时加。

    DDU 下平台不代收，税由承运商向买家收：展示仍用净价，但要让前端能标出
    「税费到付」，否则买家以为标价就是到手价。
    """
    if not (country or "").strip() or display_cents <= 0:
        return dict(_NO_TAX_DISPLAY, net_cents=max(0, display_cents),
                    gross_cents=max(0, display_cents))
    rule = await resolve_tax_rule(db, product.tenant_id, country)
    if rule is None:
        return dict(_NO_TAX_DISPLAY, net_cents=display_cents,
                    gross_cents=display_cents)

    from MAPstore.backend.platform_services.shop_tax import compute_tax

    # 展示的是单件商品价：不含运费、不含折扣，两者都在结算时才知道
    tax = compute_tax(rule, display_cents)
    inclusive = bool(tax.tax_included_in_price)
    if inclusive:
        net = max(0, display_cents - tax.tax_cents)
        gross = display_cents
    else:
        net = display_cents
        # 不代收（DDU）就不该把税加进展示价——那笔钱不经平台的手
        gross = display_cents + (tax.tax_cents if tax.collected else 0)
    return {
        "net_cents": net,
        "gross_cents": gross,
        "tax_cents": tax.tax_cents,
        "tax_rate_bps": tax.rate_bps,
        # 含税报价即含税展示；其余按净价展示（美式标价、DDU 到付）
        "display_mode": "gross" if inclusive else "net",
        "tax_included_in_price": inclusive,
        "tax_collected": bool(tax.collected),
        "tax_kind": tax.kind or "",
    }


async def resolve_product_pricing(db, product: object, variants: list | None = None,
                                  *, country: str | None = None,
                                  zone_id: str | None = None,
                                  zone_price_reader=None) -> dict:
    """返回展示价：zone 本地标价优先，否则按汇率从主档折算。

    B4-1 起额外产出税的展示口径（``net_cents`` / ``gross_cents`` /
    ``display_mode`` 等）。``price_cents`` 的语义**没有变**——含税报价下它本就
    是含税价，不含税报价下它本就是净价，改它会静默改变所有既有调用方看到的数。
    """
    variants = variants or []
    zone = await resolve_market_zone(db, product, country=country,
                                     zone_id=zone_id)
    base_prices = [_variant_price(product, v) for v in variants] or [
        product.price_cents]
    base_min = min(base_prices) if base_prices else product.price_cents
    currency = product.currency or "USD"
    source = "base"
    display_min = base_min
    scale = 1.0

    if zone:
        # Catalog callers read their own price table on the bound session;
        # other owners continue to use the authenticated Catalog RPC.
        override = (await zone_price_reader(db, product, zone)
                    if zone_price_reader is not None
                    else await catalog_client.zone_price(product.id, zone.id, db=db))
        if override and override.price_cents > 0:
            display_min = override.price_cents
            currency = (override.currency or getattr(zone, "currency", None)
                        or currency)
            source = "zone_price"
            if base_min > 0:
                scale = display_min / base_min
        else:
            target = (getattr(zone, "currency", None) or "USD").upper()
            if target != (product.currency or "USD").upper():
                rates = await _load_fx_rates(db)
                usd = _cents_to_usd(base_min, product.currency or "USD", rates)
                display_min = _usd_to_cents(usd, target, rates)
                currency = target
                source = "fx"
                if base_min > 0:
                    scale = display_min / base_min
            else:
                currency = target
                source = "zone"

    priced_variants = []
    for v in variants:
        vp = _variant_price(product, v)
        priced = max(1, int(round(vp * scale))) if scale != 1.0 else vp
        row = _variant_public(product, v)
        row["price_cents"] = priced
        priced_variants.append(row)

    tax_display = await _display_tax(db, product, country, display_min)
    return {
        "price_cents": display_min,
        **tax_display,
        "currency": currency,
        "pricing_source": source,
        "zone_id": zone.id if zone else None,
        "zone_name": zone.name if zone else None,
        "warehouse": getattr(zone, "warehouse", "") if zone else "",
        "price_from": bool(variants) and len({
            max(1, int(round(_variant_price(product, v) * scale)))
            for v in variants}) > 1 if variants else False,
        "variants": priced_variants,
    }


# 语种码别名：存储侧（ERP 生成/历史数据）与读取侧（前台请求）不一致时归一映射。
# 小写规范键 → 规范码。例如 ERP 曾用 zh-Hant/pt-BR，前台规范是 zh-TW/pt。
LOCALE_ALIASES = {"zh-hant": "zh-tw", "pt-br": "pt"}


def normalize_locale(lang: str) -> str:
    """语种码归一：小写化 + 别名映射（zh-Hant → zh-TW、pt-BR → pt）。"""
    key = (lang or "").strip().lower()
    return LOCALE_ALIASES.get(key, key)
