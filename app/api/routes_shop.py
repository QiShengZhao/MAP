"""跨境商城买家侧 API：商品浏览、运费试算、下单、订单与轨迹查询。

平台自营单商家模式：商品与运费分区挂在平台租户（slug=platform）下，
订单归属买家租户；买家只能看到自己的订单。MVP 仅支持单商品下单（qty>=1）。"""
import logging
import random
import time
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import select, update

from app.api.deps import AuthContext, get_auth
from app.config import settings
from app.domain.models import (Order, OrderItem, Product, ShippingZone,
                               Shipment, Tenant, TrackingEvent, User,
                               PLATFORM_TENANT_SLUG)
from app.infra.db import get_db

log = logging.getLogger("api.shop")
router = APIRouter(prefix="/v1/shop", tags=["shop"])

ADDRESS_FIELDS = ("name", "phone", "country", "state", "city", "line1", "zip")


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


def _quote_fee(zone: ShippingZone, qty: int) -> int:
    """运费公式：首件 base + (件数-1) × 加件费。"""
    return zone.base_fee_cents + max(qty - 1, 0) * zone.addl_item_fee_cents


async def _find_zone(db, pid: str, country: str) -> ShippingZone | None:
    """按商品所属分区匹配国家；商品未绑定分区时在全部分区里找。"""
    cc = (country or "").strip().upper()
    product = await db.get(Product, pid)
    q = select(ShippingZone).where(ShippingZone.tenant_id == product.tenant_id)
    if product.zone_id:
        q = q.where(ShippingZone.id == product.zone_id)
    for z in (await db.scalars(q)).all():
        if cc in [c.upper() for c in (z.countries or [])]:
            return z
    return None


# ---------- 浏览（免登录） ----------
@router.get("/products")
async def list_products(db=Depends(get_db)):
    ptid = await platform_tenant_id(db)
    rows = (await db.scalars(select(Product).where(
        Product.tenant_id == ptid, Product.active.is_(True))
        .order_by(Product.created_at.desc()))).all()
    return {"products": [{
        "id": p.id, "name": p.name, "description": p.description,
        "image_url": p.image_url, "price_cents": p.price_cents,
        "currency": p.currency, "stock": p.stock,
        "in_stock": p.stock > 0,
    } for p in rows]}


@router.get("/quote")
async def shipping_quote(product_id: str = Query(...), country: str = Query(...),
                         qty: int = Query(1, ge=1, le=99), db=Depends(get_db)):
    product = await db.get(Product, product_id)
    if not product or not product.active:
        raise HTTPException(404, "product not found")
    zone = await _find_zone(db, product_id, country)
    if not zone:
        raise HTTPException(422, "shipping not available for this region")
    fee = _quote_fee(zone, qty)
    return {"currency": product.currency, "shipping_fee_cents": fee,
            "subtotal_cents": product.price_cents * qty,
            "total_cents": product.price_cents * qty + fee,
            "zone": zone.name}


@router.get("/zones")
async def list_shipping_zones(db=Depends(get_db)):
    """免登录：返回可配送国家清单（前端结算国家下拉用）。"""
    ptid = await platform_tenant_id(db)
    rows = (await db.scalars(select(ShippingZone).where(
        ShippingZone.tenant_id == ptid))).all()
    return {"zones": [{"name": z.name, "countries": z.countries,
                       "base_fee_cents": z.base_fee_cents,
                       "addl_item_fee_cents": z.addl_item_fee_cents}
                      for z in rows]}


# ---------- 下单（需登录） ----------
class AddressIn(BaseModel):
    name: str = Field(..., max_length=128)
    phone: str = Field("", max_length=32)
    country: str = Field(..., min_length=2, max_length=2)
    state: str = Field("", max_length=64)
    city: str = Field(..., max_length=64)
    line1: str = Field(..., max_length=255)
    line2: str = Field("", max_length=255)
    zip: str = Field("", max_length=16)


class CreateOrderIn(BaseModel):
    product_id: str
    qty: int = Field(1, ge=1, le=99)
    address: AddressIn


@router.post("/orders")
async def create_order(req: CreateOrderIn,
                       auth: AuthContext = Depends(get_auth), db=Depends(get_db)):
    ptid = await platform_tenant_id(db)
    product = await db.get(Product, req.product_id)
    if not product or not product.active or product.tenant_id != ptid:
        raise HTTPException(404, "product not found")
    provider = getattr(product, "payment_provider", "waffo") or "waffo"
    if provider == "waffo" and not product.waffo_product_id:
        raise HTTPException(400, "product payment not configured")

    zone = await _find_zone(db, product.id, req.address.country)
    if not zone:
        raise HTTPException(422, "shipping not available for this region")

    # 原子扣库存（防超卖）：影响行数为 0 即库存不足
    res = await db.execute(update(Product).where(
        Product.id == product.id, Product.stock >= req.qty)
        .values(stock=Product.stock - req.qty))
    if res.rowcount == 0:
        raise HTTPException(409, "out of stock")

    subtotal = product.price_cents * req.qty
    fee = _quote_fee(zone, req.qty)
    total = subtotal + fee
    order_no = f"SHOP-{int(time.time() * 1000)}-{random.randint(100, 999)}"
    order = Order(tenant_id=auth.tenant_id, user_id=auth.user_id,
                  order_no=order_no, currency=product.currency,
                  subtotal_cents=subtotal, shipping_fee_cents=fee,
                  total_cents=total,
                  address=req.address.model_dump())
    db.add(order)
    await db.flush()
    db.add(OrderItem(tenant_id=auth.tenant_id, order_id=order.id,
                     product_id=product.id, product_name=product.name,
                     unit_price_cents=product.price_cents, qty=req.qty))

    # 收银台：实体商品走 Stripe Checkout（Waffo 税类不含实体商品），
    # 数字商品保留 Waffo priceSnapshot 动态定价
    user = await db.get(User, auth.user_id)
    success_url = f"{settings.BILLING_PUBLIC_URL}/desktop/#/orders"
    if provider == "stripe":
        from app.platform_services.stripe_shop import (StripeShopClient,
                                                       StripeShopError)
        try:
            client = StripeShopClient()
            session = await client.create_checkout_session(
                order_no, product.currency,
                items=[{"name": product.name,
                        "unit_amount": product.price_cents,
                        "quantity": req.qty}],
                shipping_fee_cents=fee,
                allowed_countries=[c.upper() for c in (zone.countries or [])],
                customer_email=user.email if user else None,
                success_url=success_url,
                metadata={"tenant_id": auth.tenant_id, "kind": "shop"})
        except StripeShopError as e:
            await db.rollback()
            raise HTTPException(502, f"checkout unavailable: {e}")
        order.stripe_session_id = session.get("id", "")
        checkout_url, expires_at = session.get("url"), None
    else:
        # Waffo 收银台：priceSnapshot 按订单实付总额动态定价（含运费）
        from app.platform_services.waffo import PancakeClient, WaffoError
        try:
            client = PancakeClient()
            session = await client.create_checkout_session(
                product.waffo_product_id, product.currency,
                buyer_email=user.email if user else None,
                success_url=success_url,
                metadata={"tenant_id": auth.tenant_id, "order_no": order_no,
                          "kind": "shop"},
                external_order_id=order_no,
                expires_in_seconds=1800,
                price_snapshot={"amount": f"{total / 100:.2f}",
                                "taxCategory": "digital_goods"})
        except WaffoError as e:
            await db.rollback()
            raise HTTPException(502, f"checkout unavailable: {e}")
        order.waffo_session_id = session.get("sessionId", "")
        checkout_url = session.get("checkoutUrl")
        expires_at = session.get("expiresAt")
    await db.commit()
    return {"order_id": order.id, "order_no": order_no,
            "total_cents": total,
            "checkout_url": checkout_url,
            "expires_at": expires_at}


# ---------- 我的订单 ----------
async def _restock_order(db, order) -> None:
    """按订单行回补库存（买家取消 / 超时取消 / 未发货退款共用）。"""
    items = (await db.scalars(select(OrderItem).where(
        OrderItem.order_id == order.id))).all()
    for it in items:
        await db.execute(update(Product).where(Product.id == it.product_id)
                         .values(stock=Product.stock + it.qty))


async def _rededuct_stock(db, order) -> bool:
    """原子重新扣库存（已取消订单复活用）；任一行不足则回滚已扣部分并返回 False。"""
    items = (await db.scalars(select(OrderItem).where(
        OrderItem.order_id == order.id))).all()
    deducted: list = []
    for it in items:
        res = await db.execute(update(Product).where(
            Product.id == it.product_id, Product.stock >= it.qty)
            .values(stock=Product.stock - it.qty))
        if res.rowcount == 0:
            for pid, qty in deducted:
                await db.execute(update(Product).where(Product.id == pid)
                                 .values(stock=Product.stock + qty))
            return False
        deducted.append((it.product_id, it.qty))
    return True


async def _notify_paid(db, order) -> None:
    from app.platform_services.shop_mail import notify_paid
    items = (await db.scalars(select(OrderItem).where(
        OrderItem.order_id == order.id))).all()
    await notify_paid(db, order, items)


@router.post("/orders/{order_id}/pay")
async def pay_order(order_id: str, auth: AuthContext = Depends(get_auth),
                    db=Depends(get_db)):
    """继续支付：复用仍有效的 Stripe 会话，失效则重建。"""
    order = await db.get(Order, order_id)
    if not order or order.user_id != auth.user_id:
        raise HTTPException(404, "order not found")
    if order.status != "pending_payment":
        raise HTTPException(409, f"order not payable in status '{order.status}'")
    if not order.stripe_session_id:
        raise HTTPException(400, "order payment channel unavailable")
    from app.platform_services.stripe_shop import (StripeShopClient,
                                                   StripeShopError)
    client = StripeShopClient()
    session: dict = {}
    try:
        session = await client.get_session(order.stripe_session_id)
    except StripeShopError:
        session = {}
    if session.get("payment_status") == "paid":
        # Stripe 已收款但 webhook 未落地 → 直接对账确认
        await confirm_shop_order(db, order.order_no,
                                 session.get("payment_intent") or "")
        await db.commit()
        return {"order_no": order.order_no, "checkout_url": "", "paid": True}
    if session.get("status") == "open" and session.get("url"):
        return {"order_no": order.order_no,
                "checkout_url": session["url"], "paid": False}
    # 会话已失效 → 重建（沿用下单时的商品行/运费/分区国家）
    items = (await db.scalars(select(OrderItem).where(
        OrderItem.order_id == order.id))).all()
    if len(items) != 1:
        raise HTTPException(409, "order items mismatch")
    it = items[0]
    zone = await _find_zone(db, it.product_id,
                            (order.address or {}).get("country", ""))
    if not zone:
        raise HTTPException(422, "shipping zone no longer available")
    user = await db.get(User, auth.user_id)
    try:
        new_session = await client.create_checkout_session(
            order.order_no, order.currency,
            items=[{"name": it.product_name,
                    "unit_amount": it.unit_price_cents, "quantity": it.qty}],
            shipping_fee_cents=order.shipping_fee_cents,
            allowed_countries=[c.upper() for c in (zone.countries or [])],
            customer_email=user.email if user else None,
            success_url=f"{settings.BILLING_PUBLIC_URL}/desktop/#/orders",
            metadata={"tenant_id": order.tenant_id, "kind": "shop"})
    except StripeShopError as e:
        raise HTTPException(502, f"checkout unavailable: {e}")
    order.stripe_session_id = new_session.get("id", "")
    await db.commit()
    return {"order_no": order.order_no,
            "checkout_url": new_session.get("url"), "paid": False}


@router.post("/orders/{order_id}/cancel")
async def cancel_order(order_id: str, auth: AuthContext = Depends(get_auth),
                       db=Depends(get_db)):
    """买家主动取消未支付订单并回补库存（取消后仍付款由 webhook 复活/退款兜底）。"""
    order = await db.get(Order, order_id)
    if not order or order.user_id != auth.user_id:
        raise HTTPException(404, "order not found")
    if order.status != "pending_payment":
        raise HTTPException(
            409, f"order not cancellable in status '{order.status}'")
    order.status = "cancelled"
    await _restock_order(db, order)
    await db.commit()
    return {"ok": True, "status": "cancelled"}


def _order_public(o: Order) -> dict:
    return {"id": o.id, "order_no": o.order_no, "status": o.status,
            "currency": o.currency, "subtotal_cents": o.subtotal_cents,
            "shipping_fee_cents": o.shipping_fee_cents,
            "total_cents": o.total_cents, "address": o.address,
            "paid_at": o.paid_at.isoformat() if o.paid_at else None,
            "created_at": o.created_at.isoformat()}


@router.get("/orders")
async def my_orders(auth: AuthContext = Depends(get_auth), db=Depends(get_db)):
    rows = (await db.scalars(select(Order).where(Order.user_id == auth.user_id)
                             .order_by(Order.created_at.desc()))).all()
    out = []
    for o in rows:
        d = _order_public(o)
        items = (await db.scalars(select(OrderItem).where(
            OrderItem.order_id == o.id))).all()
        d["items"] = [{"product_name": i.product_name,
                       "unit_price_cents": i.unit_price_cents, "qty": i.qty}
                      for i in items]
        out.append(d)
    return {"orders": out}


@router.get("/orders/{order_id}")
async def order_detail(order_id: str,
                       auth: AuthContext = Depends(get_auth), db=Depends(get_db)):
    order = await db.get(Order, order_id)
    if not order or order.user_id != auth.user_id:
        raise HTTPException(404, "order not found")
    d = _order_public(order)
    items = (await db.scalars(select(OrderItem).where(
        OrderItem.order_id == order.id))).all()
    d["items"] = [{"product_name": i.product_name,
                   "unit_price_cents": i.unit_price_cents, "qty": i.qty}
                  for i in items]
    shipment = await db.scalar(select(Shipment).where(
        Shipment.order_id == order.id))
    d["shipment"] = None
    if shipment:
        events = (await db.scalars(select(TrackingEvent).where(
            TrackingEvent.shipment_id == shipment.id)
            .order_by(TrackingEvent.occurred_at.desc()))).all()
        d["shipment"] = {
            "carrier": shipment.carrier, "tracking_no": shipment.tracking_no,
            "status": shipment.status,
            "shipped_at": shipment.shipped_at.isoformat(),
            "delivered_at": (shipment.delivered_at.isoformat()
                             if shipment.delivered_at else None),
            "events": [{"occurred_at": e.occurred_at.isoformat()
                        if e.occurred_at else "",
                        "location": e.location, "description": e.description}
                       for e in events],
        }
    return d


# ---------- webhook 分流入口（routes_billing 调用） ----------
async def confirm_shop_order(db, order_no: str, pay_order_id: str) -> bool:
    """SHOP- 前缀订单支付确认（Waffo / Stripe 共用）。返回 True 表示命中。

    资损兜底：订单已被超时取消但买家仍完成支付时，尝试复活（重新扣库存），
    库存不足则自动全额退款。
    """
    order = await db.scalar(select(Order).where(Order.order_no == order_no))
    if not order:
        return False
    if order.status == "pending_payment":
        order.status = "paid"
        order.paid_at = datetime.utcnow()
        order.waffo_order_id = pay_order_id  # 通用支付单号字段
        log.info("shop order paid: %s", order_no)
        await _notify_paid(db, order)
    elif order.status == "cancelled":
        order.waffo_order_id = pay_order_id
        if await _rededuct_stock(db, order):
            order.status = "paid"
            order.paid_at = datetime.utcnow()
            log.info("shop order revived after cancel: %s", order_no)
            await _notify_paid(db, order)
        else:
            order.status = "refunded"
            log.warning("shop order paid but out of stock, auto-refund: %s",
                        order_no)
            try:
                from app.platform_services.stripe_shop import StripeShopClient
                await StripeShopClient().create_refund(pay_order_id)
            except Exception:
                log.exception("auto refund failed order=%s pi=%s",
                              order_no, pay_order_id)
    return True
