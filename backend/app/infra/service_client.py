"""跨服务数据客户端：同库直查 / 异库 HTTP RPC 双态。

垂直分库后，服务不再允许直接 select 别的服务的表（tests/test_db_boundaries.py
把这条边界编译进了 CI）。跨域数据统一从这里拿，传输方式由部署形态决定：

- 单体 / 单库（默认）：目标服务未配置 *_SERVICE_URL → **复用调用方会话**
  直查（同一物理库、同一事务；零 HTTP、零行为变化）。
- 微服务 / 分库：配置 CATALOG_SERVICE_URL / ORDER_SERVICE_URL /
  PLATFORM_SERVICE_URL → 调对方 /internal/* 端点（X-Internal-Token 鉴权，
  与 routes_internal.py 同一约定），此时 db 参数被忽略。

方法一律返回 dict / SimpleNamespace 快照而非 ORM 对象——调用方拿到的是值，
不是别人库里的行，这正是服务边界本身。

原子性说明：单库模式下 adjust_stock 挂在调用方事务里，「下单 + 扣库存」
与拆分前一样原子；分库模式下扣库存在 catalog 侧独立提交，调用方失败时
必须调 release 补偿（shop_order 的下单/取消/退款路径已按此写）。
"""
from __future__ import annotations

import logging
from types import SimpleNamespace

import httpx
from fastapi import HTTPException

from app.config import settings

log = logging.getLogger("infra.service_client")

_TIMEOUT = httpx.Timeout(5.0, connect=2.0)


class ServiceClient:
    """单个远端服务的传输层。子类只写业务方法，不关心走哪条通道。

    force_local=True 用在 /internal 端点内部：端点本身就是权威侧，
    永远走本地查询，防止 URL 错配成自己时出现自调用环。
    """

    #: settings 里的 URL 字段名，如 "CATALOG_SERVICE_URL"
    url_setting: str = ""

    def __init__(self, force_local: bool = False):
        self._force_local = force_local

    @property
    def base_url(self) -> str:
        return (getattr(settings, self.url_setting, "") or "").rstrip("/")

    @property
    def remote(self) -> bool:
        return not self._force_local and bool(self.base_url)

    async def _call(self, method: str, path: str, **kw) -> dict:
        """HTTP RPC；4xx 原样透传（对方已给出语义），5xx/网络错误归一为 503。

        跨服务调用失败必须显式失败，不能静默降级——扣库存这类写操作
        「假装成功」比拒绝服务危险得多。
        """
        url = f"{self.base_url}{path}"
        try:
            async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
                r = await client.request(
                    method, url,
                    headers={"X-Internal-Token": settings.INTERNAL_TOKEN}, **kw)
        except httpx.HTTPError as exc:
            log.error("service rpc failed: %s %s (%s)", method, url, exc)
            raise HTTPException(503, "upstream service unavailable")
        if r.status_code >= 500:
            log.error("service rpc 5xx: %s %s -> %s", method, url, r.status_code)
            raise HTTPException(503, "upstream service error")
        if r.status_code >= 400:
            detail = r.json().get("detail", r.text) if r.content else r.text
            raise HTTPException(r.status_code, detail)
        return r.json() if r.content else {}


def ns(d: dict | None) -> SimpleNamespace | None:
    """dict → 属性访问快照。

    shop_common 的运费/规格辅助函数全部用 getattr 读字段，SimpleNamespace
    让既有代码不必区分「本地 ORM 行」与「远端快照」。
    """
    return SimpleNamespace(**d) if d is not None else None


class PlatformClient(ServiceClient):
    """平台域（users / tenants）。远端 = 主 API 进程。"""

    url_setting = "PLATFORM_SERVICE_URL"

    async def platform_tenant_id(self, db) -> str:
        """平台自营租户 id（不存在则惰性创建）。"""
        if self.remote:
            data = await self._call("GET", "/internal/platform/tenant")
            return data["tenant_id"]
        from sqlalchemy import select
        from app.domain.models import PLATFORM_TENANT_SLUG, Tenant
        t = await db.scalar(select(Tenant).where(
            Tenant.slug == PLATFORM_TENANT_SLUG))
        if t:
            return t.id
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

    async def user_brief(self, user_id: str, db=None) -> dict:
        """{id, email, display_name, is_platform_admin, exists}；
        不存在返回空字段而非 404——署名/通知场景缺人不该让主流程失败，
        需要硬校验的调用方看 exists。"""
        empty = {"id": user_id or "", "email": "", "display_name": "",
                 "is_platform_admin": False, "exists": False}
        if not user_id:
            return empty
        if self.remote:
            return await self._call("GET", f"/internal/platform/users/{user_id}")
        from app.domain.models import User
        u = await db.get(User, user_id)
        if not u:
            return empty
        return {"id": user_id, "email": u.email or "",
                "display_name": u.display_name or "",
                "is_platform_admin": bool(u.is_platform_admin),
                "exists": True}

    # ---------- 商家店铺（SellerShop，platform 域门面） ----------
    async def seller_shop_by_slug(self, slug: str, db=None) -> dict:
        """按店铺 slug 查店铺；不存在返回 exists=False（不抛 404）。"""
        empty = {"exists": False, "id": "", "tenant_id": "", "store_name": "",
                 "store_slug": "", "store_logo": "", "description": "",
                 "store_names": {}, "status": "", "commission_rate_bps": 0}
        if not slug:
            return empty
        if self.remote:
            return await self._call(
                "GET", f"/internal/platform/shops/{slug}")
        from sqlalchemy import select
        from app.domain.models import SellerShop
        s = await db.scalar(select(SellerShop).where(
            SellerShop.store_slug == slug))
        if not s:
            return empty
        return {"exists": True, "id": s.id, "tenant_id": s.tenant_id,
                "store_name": s.store_name, "store_slug": s.store_slug,
                "store_logo": s.store_logo, "description": s.description,
                "store_names": s.names or {},
                "status": s.status,
                "commission_rate_bps": s.commission_rate_bps}

    async def seller_shop_by_tenant(self, tenant_id: str, db=None) -> dict:
        """按卖家租户查店铺；不存在返回 exists=False。"""
        empty = {"exists": False, "id": "", "tenant_id": tenant_id or "",
                 "store_name": "", "store_slug": "", "store_logo": "",
                 "description": "", "status": "", "commission_rate_bps": 0}
        if not tenant_id:
            return empty
        if self.remote:
            return await self._call(
                "GET", f"/internal/platform/shops/by-tenant/{tenant_id}")
        from sqlalchemy import select
        from app.domain.models import SellerShop
        s = await db.scalar(select(SellerShop).where(
            SellerShop.tenant_id == tenant_id))
        if not s:
            return empty
        return {"exists": True, "id": s.id, "tenant_id": s.tenant_id,
                "store_name": s.store_name, "store_slug": s.store_slug,
                "store_logo": s.store_logo, "description": s.description,
                "status": s.status,
                "commission_rate_bps": s.commission_rate_bps}

    async def list_active_seller_shops(self, db=None) -> list[dict]:
        """营业中的店铺列表（买家逛店铺入口）。"""
        if self.remote:
            return await self._call("GET", "/internal/platform/shops")
        from sqlalchemy import select
        from app.domain.models import SellerShop
        rows = (await db.scalars(select(SellerShop).where(
            SellerShop.status == "active")
            .order_by(SellerShop.store_name))).all()
        return [{"id": s.id, "tenant_id": s.tenant_id,
                 "store_name": s.store_name, "store_slug": s.store_slug,
                 "store_logo": s.store_logo, "description": s.description,
                 "status": s.status,
                 "commission_rate_bps": s.commission_rate_bps}
                for s in rows]


class CatalogClient(ServiceClient):
    """商品域（products / variants）。"""

    url_setting = "CATALOG_SERVICE_URL"

    async def products_brief(self, product_ids: list[str], db=None
                             ) -> dict[str, SimpleNamespace]:
        """下单/试算所需的商品快照：{id: ns(...)}，字段与 Product 列同名。"""
        ids = [i for i in dict.fromkeys(product_ids) if i]
        if not ids:
            return {}
        if self.remote:
            data = await self._call("POST", "/internal/catalog/products-brief",
                                    json={"product_ids": ids})
            return {p["id"]: ns(p) for p in data["products"]}
        from sqlalchemy import select
        from app.domain.models import Product
        rows = (await db.scalars(select(Product).where(
            Product.id.in_(ids)))).all()
        return {p.id: ns(product_snapshot(p)) for p in rows}

    async def variants_brief(self, product_ids: list[str], db=None
                             ) -> dict[str, list[SimpleNamespace]]:
        """在售规格快照，按 product_id 归组、sort_order 排序。"""
        ids = [i for i in dict.fromkeys(product_ids) if i]
        if not ids:
            return {}
        if self.remote:
            data = await self._call("POST", "/internal/catalog/variants-brief",
                                    json={"product_ids": ids})
            out: dict[str, list[SimpleNamespace]] = {}
            for v in data["variants"]:
                out.setdefault(v["product_id"], []).append(ns(v))
            return out
        from sqlalchemy import select
        from app.domain.models import ProductVariant
        rows = (await db.scalars(select(ProductVariant).where(
            ProductVariant.product_id.in_(ids),
            ProductVariant.active.is_(True))
            .order_by(ProductVariant.sort_order, ProductVariant.sku))).all()
        out = {}
        for v in rows:
            out.setdefault(v.product_id, []).append(ns(variant_snapshot(v)))
        return out

    async def bundle_lines(self, product_id: str, quantity: int, *,
                           tenant_id: str, db=None) -> list[dict]:
        """读取捆绑定义并校验子件库存，订单域不直查 catalog 表。"""
        payload = {"product_id": product_id, "quantity": quantity,
                   "tenant_id": tenant_id}
        if self.remote:
            data = await self._call("POST", "/internal/catalog/bundle-lines",
                                    json=payload)
            return data.get("lines", [])
        from sqlalchemy import select
        from MAPstore.backend.domain.c4_product_model import ProductBundleItem
        from app.domain.models import Product
        parent = await db.scalar(select(Product).where(
            Product.id == product_id, Product.tenant_id == tenant_id))
        if parent is None or getattr(parent, "product_kind", "simple") != "bundle":
            return []
        items = (await db.scalars(select(ProductBundleItem).where(
            ProductBundleItem.parent_id == product_id,
            ProductBundleItem.tenant_id == tenant_id))).all()
        if not items:
            raise ValueError("bundle has no child items")
        children = (await db.scalars(select(Product).where(
            Product.id.in_([item.child_id for item in items]),
            Product.tenant_id == tenant_id, Product.active.is_(True)))).all()
        by_id = {child.id: child for child in children}
        lines = []
        for item in items:
            child = by_id.get(item.child_id)
            if child is None:
                raise ValueError(f"bundle child unavailable: {item.child_id}")
            qty = item.qty * quantity
            if (child.stock or 0) - (child.reserved_stock or 0) < qty:
                raise ValueError(f"bundle child out of stock: {child.name}")
            lines.append({"product_id": child.id, "qty": qty})
        return lines

    async def adjust_stock(self, lines: list[dict], *, release: bool = False,
                           idempotency_key: str = "", db=None) -> bool:
        """扣减（或回补）库存，整批原子成功/失败；False = 库存不足。

        lines: [{"product_id", "variant_id"("" 表示主档), "qty"}]

        单库模式挂在调用方事务里（由调用方 commit，与下单同生共死）；
        分库模式在 catalog 侧独立提交，幂等键防支付回调重放重复扣减，
        调用方失败时必须以 release=True 补偿。
        """
        payload = {"lines": lines, "release": release,
                   "idempotency_key": idempotency_key}
        if self.remote:
            data = await self._call("POST", "/internal/catalog/stock/adjust",
                                    json=payload)
            return bool(data.get("ok"))
        return await adjust_stock_local(db, lines, release=release)


class OrderClient(ServiceClient):
    """交易域（orders / order_items）。"""

    url_setting = "ORDER_SERVICE_URL"

    async def delivered_items(self, user_id: str, db=None) -> list[dict]:
        """已妥投订单的行清单（评价资格的数据源），含所属订单号。"""
        if self.remote:
            data = await self._call(
                "GET", f"/internal/orders/delivered-items/{user_id}")
            return data["items"]
        from sqlalchemy import select
        from app.domain.models import Order, OrderItem
        rows = (await db.execute(
            select(OrderItem, Order.order_no).join(
                Order, Order.id == OrderItem.order_id)
            .where(Order.user_id == user_id,
                   Order.status == "delivered"))).all()
        return [{**order_item_snapshot(it), "order_no": order_no}
                for it, order_no in rows]

    async def review_item(self, order_item_id: str, user_id: str, db=None
                          ) -> dict | None:
        """评价资格校验：该订单行属于该用户则返回快照（含 delivered 标记），
        否则 None。归属校验必须在 order 域内做，评价服务拿不到订单表。"""
        if self.remote:
            try:
                return await self._call(
                    "GET", f"/internal/orders/review-item/{order_item_id}",
                    params={"user_id": user_id})
            except HTTPException as exc:
                if exc.status_code == 404:
                    return None
                raise
        from app.domain.models import Order, OrderItem
        it = await db.get(OrderItem, order_item_id)
        if not it:
            return None
        o = await db.get(Order, it.order_id)
        if not o or o.user_id != user_id:
            return None
        return {**order_item_snapshot(it), "order_no": o.order_no,
                "delivered": o.status == "delivered"}

    async def order_nos(self, order_ids: list[str], db=None) -> dict[str, str]:
        """批量取订单号 {order_id: order_no}（工单列表展示用）。"""
        ids = [i for i in dict.fromkeys(order_ids) if i]
        if not ids:
            return {}
        if self.remote:
            data = await self._call("POST", "/internal/orders/order-nos",
                                    json={"order_ids": ids})
            return data["order_nos"]
        from sqlalchemy import select
        from app.domain.models import Order
        rows = (await db.execute(select(Order.id, Order.order_no)
                                 .where(Order.id.in_(ids)))).all()
        return {oid: ono for oid, ono in rows}

    async def order_brief(self, order_id: str, db=None) -> dict | None:
        """{id, order_no, tenant_id, user_id, guest_email, status}。"""
        if not order_id:
            return None
        if self.remote:
            try:
                return await self._call(
                    "GET", f"/internal/orders/{order_id}/brief")
            except HTTPException as exc:
                if exc.status_code == 404:
                    return None
                raise
        from app.domain.models import Order
        o = await db.get(Order, order_id)
        return order_brief_snapshot(o) if o else None

    async def order_brief_for_user(self, order_id: str, tenant_id: str,
                                   user_id: str, db=None) -> dict | None:
        """带归属校验的订单概要：只能拿到自己租户下自己的订单。"""
        if self.remote:
            try:
                return await self._call(
                    "GET", f"/internal/orders/{order_id}/brief",
                    params={"tenant_id": tenant_id, "user_id": user_id})
            except HTTPException as exc:
                if exc.status_code == 404:
                    return None
                raise
        from sqlalchemy import select
        from app.domain.models import Order
        o = await db.scalar(select(Order).where(
            Order.id == order_id, Order.tenant_id == tenant_id,
            Order.user_id == user_id))
        return order_brief_snapshot(o) if o else None

    async def verify_guest_order(self, order_no: str, token: str, db=None
                                 ) -> dict | None:
        """访客订单号 + 令牌验证；通过返回订单概要，失败返回 None。

        令牌哈希比对必须发生在 order 域内部——support 库里既没有订单行，
        也不该拿到 guest_token_hash。
        """
        if self.remote:
            try:
                return await self._call(
                    "POST", "/internal/orders/verify-guest",
                    json={"order_no": order_no, "token": token})
            except HTTPException as exc:
                if exc.status_code == 404:
                    return None
                raise
        import hashlib
        import secrets as _secrets
        from sqlalchemy import select
        from app.domain.models import Order
        o = await db.scalar(select(Order).where(
            Order.order_no == (order_no or "").strip()))
        stored = getattr(o, "guest_token_hash", "") if o else ""
        digest = hashlib.sha256(
            (token or "").strip().encode()).hexdigest() if token else ""
        if not o or not stored or not digest \
                or not _secrets.compare_digest(stored, digest):
            return None
        return order_brief_snapshot(o)


# ---------- 快照序列化（本地直查与 /internal 端点共用同一形状） ----------

def product_snapshot(p) -> dict:
    return {"id": p.id, "tenant_id": p.tenant_id, "name": p.name,
            "description": p.description, "image_url": p.image_url,
            "price_cents": p.price_cents, "currency": p.currency,
            "stock": p.stock, "weight_g": p.weight_g,
            "option_names": getattr(p, "option_names", None) or [],
            "category_id": getattr(p, "category_id", "") or "",
            "zone_id": p.zone_id, "active": p.active,
            "payment_provider": getattr(p, "payment_provider", "waffo"),
            "product_kind": getattr(p, "product_kind", "simple"),
            "waffo_product_id": p.waffo_product_id,
            "names": getattr(p, "names", None) or {},
            "descriptions": getattr(p, "descriptions", None) or {}}


def variant_snapshot(v) -> dict:
    return {"id": v.id, "product_id": v.product_id, "sku": v.sku,
            "options": v.options or {}, "price_cents": v.price_cents,
            "stock": v.stock, "weight_g": v.weight_g,
            "image_url": v.image_url, "active": v.active,
            "sort_order": v.sort_order}


def order_brief_snapshot(o) -> dict:
    return {"id": o.id, "order_no": o.order_no, "tenant_id": o.tenant_id,
            "user_id": o.user_id or "",
            "guest_email": getattr(o, "guest_email", "") or "",
            "status": o.status}


def order_item_snapshot(it) -> dict:
    return {"order_item_id": it.id, "order_id": it.order_id,
            "product_id": it.product_id,
            "variant_id": getattr(it, "variant_id", "") or "",
            "variant_sku": getattr(it, "variant_sku", "") or "",
            "variant_label": getattr(it, "variant_label", "") or "",
            "product_name": it.product_name, "qty": it.qty}


async def adjust_stock_local(db, lines: list[dict], *, release: bool) -> bool:
    """整批库存增减（单库路径 / catalog /internal 端点共用）。

    扣减用 `stock >= qty` 条件更新：任何一行不满足即整批失败（不 commit，
    事务归调用方管——单库模式与下单同事务，端点模式由端点自己包事务）。
    """
    from sqlalchemy import update
    from app.domain.models import Product, ProductVariant
    sign = 1 if release else -1
    for line in lines:
        qty = int(line["qty"])
        vid = line.get("variant_id") or ""
        if vid:
            q = update(ProductVariant).where(ProductVariant.id == vid)
            col = ProductVariant.stock
        else:
            q = update(Product).where(Product.id == line["product_id"])
            col = Product.stock
        if not release:
            q = q.where(col >= qty)
        res = await db.execute(q.values(stock=col + sign * qty))
        if res.rowcount != 1:
            return False
    return True


platform_client = PlatformClient()
catalog_client = CatalogClient()
order_client = OrderClient()
