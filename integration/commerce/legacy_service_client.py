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

import asyncio
import logging
from types import SimpleNamespace

import httpx
from fastapi import HTTPException
from fastapi.encoders import jsonable_encoder

from thor.core.config import settings
from thor.core.db_bindings import CATALOG, ORDER, SUPPORT

log = logging.getLogger("infra.service_client")


_TIMEOUT = httpx.Timeout(5.0, connect=2.0)
# Platform currently lives on a remote Neon region while the commerce services
# run in HK. A cold TLS/database wake-up is routinely ~6s, so the generic 5s
# budget turns a healthy authoritative read into a false 503. Keep ordinary
# service RPCs tight, but give cross-region identity/shop reads and the outer
# Stripe webhook hop explicit end-to-end budgets.
_PLATFORM_TIMEOUT = httpx.Timeout(10.0, connect=2.0)
_CATALOG_TIMEOUT = httpx.Timeout(15.0, connect=2.0)
_STRIPE_WEBHOOK_TIMEOUT = httpx.Timeout(15.0, connect=2.0)
_READ_RETRY_DELAY = 0.2


class StockAdjustResult(dict):
    """Dict response compatible with legacy boolean stock callers."""
    def __bool__(self):
        return bool(self.get("ok"))


class ServiceClient:
    """单个远端服务的传输层。子类只写业务方法，不关心走哪条通道。

    force_local=True 用在 /internal 端点内部：端点本身就是权威侧，
    永远走本地查询，防止 URL 错配成自己时出现自调用环。
    """

    #: settings 里的 URL 字段名，如 "CATALOG_SERVICE_URL"
    url_setting: str = ""
    request_timeout: httpx.Timeout = _TIMEOUT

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
        headers = {"X-Internal-Token": settings.INTERNAL_TOKEN}
        headers.update(kw.pop("headers", {}) or {})
        # Internal DTOs may contain datetimes/UUIDs copied from authoritative
        # ORM snapshots.  Normalize them at the single transport boundary so
        # every RPC emits valid JSON instead of failing inside httpx before the
        # request reaches the owning service.
        if "json" in kw:
            kw["json"] = jsonable_encoder(kw["json"])
        # One bounded retry is reserved for safe reads.  Cross-region platform
        # identity resolution can hit a transient database/TLS cold start; a
        # second GET is safe, while retrying stock/payment writes here would be
        # money-unsafe unless that endpoint supplies its own idempotency key.
        attempts = 2 if method.upper() in {"GET", "HEAD"} else 1
        r = None
        for attempt in range(attempts):
            try:
                async with httpx.AsyncClient(timeout=self.request_timeout) as client:
                    r = await client.request(
                        method, url,
                        headers=headers, **kw)
            except httpx.HTTPError as exc:
                if attempt + 1 < attempts:
                    log.warning("service rpc transient failure, retrying: %s %s (%s)",
                                method, url, exc)
                    await asyncio.sleep(_READ_RETRY_DELAY)
                    continue
                log.error("service rpc failed: %s %s (%s)", method, url, exc)
                raise HTTPException(503, "upstream service unavailable")
            if r.status_code >= 500 and attempt + 1 < attempts:
                log.warning("service rpc transient 5xx, retrying: %s %s -> %s",
                            method, url, r.status_code)
                await asyncio.sleep(_READ_RETRY_DELAY)
                continue
            break
        assert r is not None
        if r.status_code >= 500:
            log.error("service rpc 5xx: %s %s -> %s", method, url, r.status_code)
            raise HTTPException(503, "upstream service error")
        if r.status_code >= 400:
            detail = r.json().get("detail", r.text) if r.content else r.text
            raise HTTPException(r.status_code, detail)
        return r.json() if r.content else {}


def _local_compat_allowed(db) -> bool:
    """Allow legacy in-process calls only outside production.

    Test/dev monoliths may pass the shared session explicitly.  A production
    process must have the owning service URL and can never use this path.
    """
    return db is not None and (
        settings.DB_ALLOW_SHARED_FALLBACK or settings.ENV != "production")


def ns(d: dict | None) -> SimpleNamespace | None:
    """dict → 属性访问快照。

    shop_common 的运费/规格辅助函数全部用 getattr 读字段，SimpleNamespace
    让既有代码不必区分「本地 ORM 行」与「远端快照」。
    """
    return SimpleNamespace(**d) if d is not None else None


class PlatformClient(ServiceClient):
    """平台域（users / tenants）。远端 = 主 API 进程。"""

    url_setting = "PLATFORM_SERVICE_URL"
    request_timeout = _PLATFORM_TIMEOUT

    async def record_usage(self, payload: dict, db=None) -> bool:
        """Record platform-owned usage through its RPC boundary."""
        if self.remote:
            await self._call("POST", "/internal/platform/usage-records",
                             json=payload)
            return True
        from thor.domain.models import UsageRecord
        db.add(UsageRecord(**payload))
        await db.commit()
        return True

    async def platform_tenant_id(self, db) -> str:
        """平台自营租户 id（不存在则惰性创建）。"""
        if self.remote:
            data = await self._call("GET", "/internal/platform/tenant")
            return data["tenant_id"]
        from sqlalchemy import select
        from thor.domain.models import PLATFORM_TENANT_SLUG, Tenant
        t = await db.scalar(select(Tenant).where(
            Tenant.slug == PLATFORM_TENANT_SLUG))
        if t:
            return t.id
        db.add(Tenant(name="平台自营", slug=PLATFORM_TENANT_SLUG,
                      plan="enterprise", commerce_kind="self_operated"))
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
        from thor.domain.models import User
        u = await db.get(User, user_id)
        if not u:
            return empty
        return {"id": user_id, "email": u.email or "",
                "display_name": u.display_name or "",
                "is_platform_admin": bool(u.is_platform_admin),
                "exists": True}

    async def erp_identity(self, user_id: str, tenant_id: str, db=None, *, enforce_scope: bool = True) -> dict:
        if self.remote:
            return await self._call("GET", "/internal/platform/erp-identity",
                                    params={"user_id": user_id, "tenant_id": tenant_id, "enforce_scope": enforce_scope})
        from thor.security.erp_identity import resolve_erp_identity
        if db is None:
            from thor.core.db import SessionLocal
            async with SessionLocal() as session:
                return await resolve_erp_identity(session, user_id, tenant_id, enforce_scope=enforce_scope)
        return await resolve_erp_identity(db, user_id, tenant_id, enforce_scope=enforce_scope)

    async def resolve_agent_account(self, account_id: str) -> dict:
        """Resolve an active AgentServiceAccount for a commerce MCP call.

        This is intentionally remote-only in split service deployments: a
        commerce database must never import or query the platform identity
        table directly.
        """
        if not account_id:
            raise HTTPException(401, "missing agent account id")
        if not self.remote:
            raise HTTPException(503, "platform agent authentication unavailable")
        return await self._call(
            "POST", "/internal/agent/resolve",
            headers={"X-Agent-Account-Id": account_id}, json={})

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
        from thor.domain.models import SellerShop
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
        from thor.domain.models import SellerShop
        s = await db.scalar(select(SellerShop).where(
            SellerShop.tenant_id == tenant_id))
        if not s:
            return empty
        return {"exists": True, "id": s.id, "tenant_id": s.tenant_id,
                "store_name": s.store_name, "store_slug": s.store_slug,
                "store_logo": s.store_logo, "description": s.description,
                "status": s.status,
                "commission_rate_bps": s.commission_rate_bps}

    async def ensure_platform_shop(self, db=None) -> dict:
        """Return the canonical platform storefront, creating it once.

        Catalog and Order call the Platform-owned RPC; only the Platform
        process is allowed to mutate ``seller_shops``.  The unique tenant and
        slug constraints make concurrent first visits idempotent.
        """
        if self.remote:
            return await self._call(
                "POST", "/internal/platform/shops/ensure-platform")
        from sqlalchemy import select
        from sqlalchemy.exc import IntegrityError
        from thor.domain.models import SellerShop

        tenant_id = await self.platform_tenant_id(db)
        existing = await db.scalar(select(SellerShop).where(
            SellerShop.tenant_id == tenant_id))
        if existing is None:
            db.add(SellerShop(
                tenant_id=tenant_id,
                store_name="平台自营",
                store_slug="platform",
                status="active",
                commission_rate_bps=0,
            ))
            try:
                await db.flush()
            except IntegrityError:
                await db.rollback()
        result = await self.seller_shop_by_tenant(tenant_id, db)
        if not result.get("exists"):
            raise HTTPException(503, "platform shop not ready")
        return result

    async def apply_seller_shop(self, *, tenant_id: str, store_name: str,
                                store_slug: str, store_logo: str = "",
                                description: str = "", contact_email: str = "",
                                names: dict | None = None, db=None) -> dict:
        """Create/update a seller-shop application at the platform boundary."""
        payload = {"tenant_id": tenant_id, "store_name": store_name,
                   "store_slug": store_slug, "store_logo": store_logo,
                   "description": description, "contact_email": contact_email,
                   "names": names or {}}
        if self.remote:
            return await self._call("POST", "/internal/platform/shops/apply",
                                    json=payload)
        from sqlalchemy import select
        from sqlalchemy.exc import IntegrityError
        from thor.domain.models import SellerShop
        shop = await db.scalar(select(SellerShop).where(
            SellerShop.tenant_id == tenant_id))
        if shop is not None and shop.status in ("active", "approved"):
            raise HTTPException(409, f"shop already {shop.status}")
        duplicate = await db.scalar(select(SellerShop.id).where(
            SellerShop.store_slug == store_slug,
            SellerShop.tenant_id != tenant_id,
        ))
        if duplicate:
            raise HTTPException(409, "store_slug already taken")
        if shop is None:
            shop = SellerShop(**payload)
            shop.status = "apply"
            db.add(shop)
        else:
            for key in ("store_name", "store_slug", "store_logo", "description",
                        "contact_email"):
                setattr(shop, key, payload[key])
            shop.names = payload["names"]
            shop.status = "apply"
        try:
            await db.flush()
        except IntegrityError as exc:
            await db.rollback()
            raise HTTPException(409, "store_slug already taken") from exc
        return {"ok": True, "shop_id": shop.id, "status": shop.status,
                "store_slug": shop.store_slug}

    async def list_active_seller_shops(self, db=None) -> list[dict]:
        """营业中的店铺列表（买家逛店铺入口）。"""
        if self.remote:
            return await self._call("GET", "/internal/platform/shops")
        from sqlalchemy import select
        from thor.domain.models import SellerShop
        rows = (await db.scalars(select(SellerShop).where(
            SellerShop.status == "active")
            .order_by(SellerShop.store_name))).all()
        return [{"id": s.id, "tenant_id": s.tenant_id,
                 "store_name": s.store_name, "store_slug": s.store_slug,
                 "store_logo": s.store_logo, "description": s.description,
                 "status": s.status,
                 "commission_rate_bps": s.commission_rate_bps}
                for s in rows]


class AgentClient(ServiceClient):
    """Agent-owned persistence and execution boundary."""

    url_setting = "AGENT_SERVICE_URL"

    async def record_decision(self, payload: dict) -> dict:
        if not self.remote:
            raise HTTPException(503, "agent RPC unavailable")
        return await self._call("POST", "/internal/agent/decisions",
                                json={"payload": payload})

    async def decision_context(self, tenant_id: str, run_id: str) -> dict:
        if not self.remote:
            raise HTTPException(503, "agent RPC unavailable")
        return await self._call("GET", "/internal/agent/decision-context",
                                params={"tenant_id": tenant_id,
                                        "run_id": run_id})


class CatalogClient(ServiceClient):
    """商品域（products / variants）。"""

    # Public Catalog reads may fan out to the cross-region Platform authority
    # on a cold cache.  The API gateway must outlive that bounded downstream
    # call instead of returning 503 while Catalog completes successfully.
    request_timeout = _CATALOG_TIMEOUT

    url_setting = "CATALOG_SERVICE_URL"

    async def published_signal_events(self, *, after_published_at: str = "",
                                      after_id: str = "", limit: int = 500) -> dict:
        """Read Commerce outbox DTOs through its authenticated owner API."""
        if not self.remote:
            raise HTTPException(503, "Commerce event service unavailable")
        params = {"limit": max(1, min(int(limit), 500))}
        if after_published_at:
            params["after_published_at"] = after_published_at
        if after_id:
            params["after_id"] = after_id
        return await self._call(
            "GET", "/internal/catalog/signals/published-events",
            params=params)

    async def list_synonyms(self, tenant_id: str, db=None) -> list[dict]:
        """Read Catalog-owned search synonyms as value DTOs.

        The optional local path is only a single-process compatibility mode.
        When no caller session is supplied it opens the Catalog-bound session
        itself; an ERP route therefore never hands its ERP session to Catalog.
        """
        if self.remote:
            data = await self._call(
                "GET", "/internal/catalog/search-synonyms",
                params={"tenant_id": tenant_id})
            return data.get("synonyms", [])
        if db is None:
            from thor.core.db import session_for
            async with session_for(CATALOG) as catalog_db:
                return await self.list_synonyms(tenant_id, db=catalog_db)
        raise HTTPException(503, "service RPC unavailable")
        data = await search_synonyms(tenant_id=tenant_id, db=db)
        return data.get("synonyms", [])

    async def upsert_synonym(self, *, tenant_id: str, term: str,
                             aliases: list[str] | None = None,
                             db=None) -> dict:
        """Upsert a synonym through the Catalog authority boundary."""
        payload = {"tenant_id": tenant_id, "term": term,
                   "aliases": list(aliases or [])}
        if self.remote:
            return await self._call("POST", "/internal/catalog/search-synonyms",
                                    json=payload)
        if db is None:
            from thor.core.db import session_for
            async with session_for(CATALOG) as catalog_db:
                return await self.upsert_synonym(db=catalog_db, **payload)
        raise HTTPException(503, "service RPC unavailable")
        return await search_synonym_upsert(SynonymUpsertIn(**payload), db=db)

    async def delete_synonym(self, *, tenant_id: str, synonym_id: str,
                             db=None) -> dict:
        """Delete a tenant-scoped synonym through Catalog."""
        if self.remote:
            return await self._call(
                "DELETE", f"/internal/catalog/search-synonyms/{synonym_id}",
                params={"tenant_id": tenant_id})
        if db is None:
            from thor.core.db import session_for
            async with session_for(CATALOG) as catalog_db:
                return await self.delete_synonym(
                    tenant_id=tenant_id, synonym_id=synonym_id, db=catalog_db)
        raise HTTPException(503, "service RPC unavailable")
        return await search_synonym_delete(
            synonym_id=synonym_id, tenant_id=tenant_id, db=db)

    async def categories(self, tenant_id: str, db=None) -> list[dict]:
        if self.remote:
            data = await self._call("GET", f"/internal/catalog/categories/{tenant_id}")
            return data.get("categories", [])
        raise HTTPException(503, "catalog RPC unavailable")

    async def collection_product_ids(self, tenant_id: str, handle: str,
                                     db=None) -> dict:
        """Resolve a real tenant collection through Catalog authority."""
        from urllib.parse import quote
        if self.remote:
            return await self._call(
                "GET", f"/internal/catalog/collections/{quote(handle, safe='')}",
                params={"tenant_id": tenant_id})
        raise HTTPException(503, "catalog RPC unavailable")

    async def create_product(self, payload: dict, db=None) -> dict:
        if self.remote:
            return await self._call("POST", "/internal/catalog/products/create",
                                    json={"tenant_id": payload["tenant_id"],
                                          "product": payload,
                                          "operation_id": payload.get("operation_id", "")})
        if db is not None:
            raise HTTPException(503, "service RPC unavailable")
            return await product_create(ProductCreateIn(
                tenant_id=payload["tenant_id"], product=payload,
                operation_id=payload.get("operation_id", "")), db)
        raise HTTPException(503, "catalog product RPC unavailable")

    async def list_products(self, *, tenant_id: str, keyword: str = "",
                            category_id: str = "", active: bool | None = None,
                            product_ids: list[str] | None = None,
                            low_stock_only: bool = False,
                            page: int = 1, page_size: int = 20, db=None) -> dict:
        if not self.remote and db is None:
            raise HTTPException(503, "catalog product RPC unavailable")
        if not self.remote:
            raise HTTPException(503, "service RPC unavailable")
            return await product_list(ProductListIn(tenant_id=tenant_id, keyword=keyword,
                                                    category_id=category_id, active=active,
                                                    product_ids=product_ids,
                                                    low_stock_only=low_stock_only,
                                                    page=page, page_size=page_size), db)
        return await self._call("POST", "/internal/catalog/products/list", json={
            "tenant_id": tenant_id, "keyword": keyword, "category_id": category_id,
            "active": active, "product_ids": product_ids,
            "low_stock_only": low_stock_only, "page": page, "page_size": page_size})

    async def update_product(self, *, tenant_id: str, product_id: str,
                             patch: dict, operation_id: str = "", db=None) -> dict:
        if not self.remote and db is None:
            raise HTTPException(503, "catalog product RPC unavailable")
        if not self.remote:
            raise HTTPException(503, "service RPC unavailable")
            return await product_update(ProductUpdateIn(
                tenant_id=tenant_id, product_id=product_id, patch=patch,
                operation_id=operation_id), db)
        return await self._call("POST", "/internal/catalog/products/update", json={
            "tenant_id": tenant_id, "product_id": product_id, "patch": patch,
            "operation_id": operation_id})

    async def batch_products(self, *, tenant_id: str, action: str, ids: list[str],
                             category_id: str = "", price_cents: int | None = None,
                             currency: str = "", operation_id: str = "", db=None) -> dict:
        if not self.remote and db is None:
            raise HTTPException(503, "catalog product RPC unavailable")
        if not self.remote:
            raise HTTPException(503, "service RPC unavailable")
            return await product_batch(ProductBatchIn(
                tenant_id=tenant_id, action=action, ids=ids,
                category_id=category_id, price_cents=price_cents,
                currency=currency, operation_id=operation_id), db)
        return await self._call("POST", "/internal/catalog/products/batch", json={
            "tenant_id": tenant_id, "action": action, "ids": ids,
            "category_id": category_id, "price_cents": price_cents,
            "currency": currency, "operation_id": operation_id})

    async def upsert_product_draft(self, *, tenant_id: str, payload: dict,
                                   previous_product_id: str = "",
                                   proposed_update: bool = False,
                                   operation_id: str = "",
                                   db=None) -> dict:
        """Create/update an ERP product draft through the catalog boundary.

        ERP deliberately receives value snapshots rather than catalog ORM
        instances.  The endpoint is also used in monolith mode by tests and
        deployments that expose the internal catalog RPC locally.
        """
        body = {"tenant_id": tenant_id, "payload": payload,
                "previous_product_id": previous_product_id,
                "proposed_update": proposed_update,
                "operation_id": operation_id}
        if not self.remote:
            if db is not None:
                raise HTTPException(503, "service RPC unavailable")
                return await product_draft(ProductDraftIn(**body), db)
            raise HTTPException(503, "catalog product RPC unavailable")
        return await self._call("POST", "/internal/catalog/products/draft",
                                json=body)

    async def import_products(self, *, tenant_id: str, rows: list[dict],
                              source: str, db=None) -> dict:
        """Import product DTOs without exposing catalog ORM to ERP."""
        if not self.remote:
            if db is None:
                raise HTTPException(503, "catalog product RPC unavailable")
            raise HTTPException(503, "service RPC unavailable")
            return await product_import(ProductImportIn(
                tenant_id=tenant_id, source=source, rows=rows), db)
        return await self._call("POST", "/internal/catalog/products/import",
                                json={"tenant_id": tenant_id, "source": source,
                                      "rows": rows})

    async def preview_product_import(self, *, tenant_id: str, source: str,
                                     external_ids: list[str], db=None) -> dict:
        """Ask Catalog for source-reference state without writing products."""
        if not self.remote:
            raise HTTPException(503, "catalog product RPC unavailable")
        return await self._call(
            "POST", "/internal/catalog/products/import/preview",
            json={"tenant_id": tenant_id, "source": source,
                  "external_ids": external_ids})

    async def import_product_drafts(self, *, tenant_id: str, source: str,
                                    rows: list[dict], update_existing: bool = False,
                                    db=None) -> dict:
        """Apply normalized rows as inactive Catalog-owned drafts.

        This is deliberately a separate owner RPC from the historical import
        endpoint: untrusted source inventory is stripped and existing active
        products are never changed unless the caller explicitly opts in.
        """
        if not self.remote:
            raise HTTPException(503, "catalog product RPC unavailable")
        return await self._call(
            "POST", "/internal/catalog/products/import/drafts",
            json={"tenant_id": tenant_id, "source": source, "rows": rows,
                  "update_existing": update_existing})

    async def tenant_products(self, tenant_id: str, *, limit: int = 200,
                              offset: int = 0,
                              include_inactive: bool = True,
                              db=None) -> list[dict]:
        if not self.remote:
            if db is None:
                raise HTTPException(503, "catalog products RPC unavailable")
            raise HTTPException(503, "service RPC unavailable")
            data = await tenant_products(tenant_id=tenant_id, limit=limit,
                                         offset=offset,
                                         include_inactive=include_inactive,
                                         db=db)
            return data.get("products", [])
        params = {"tenant_id": tenant_id, "limit": limit,
                  "include_inactive": include_inactive}
        if offset:
            params["offset"] = offset
        data = await self._call("GET", "/internal/catalog/products",
                                params=params)
        return data.get("products", [])

    async def tenant_products_page(self, tenant_id: str, *, limit: int = 200,
                                   offset: int = 0,
                                   include_inactive: bool = True,
                                   db=None) -> dict:
        """Return Catalog product page metadata without unbounded slicing."""
        if self.remote:
            return await self._call(
                "GET", "/internal/catalog/products",
                params={"tenant_id": tenant_id, "limit": limit,
                        "offset": offset,
                        "include_inactive": include_inactive})
        raise HTTPException(503, "catalog products RPC unavailable")

    async def inventory_page(self, tenant_id: str, *, page: int = 1,
                             page_size: int = 100,
                             include_inactive: bool = False,
                             db=None) -> dict:
        """Read one bounded inventory page from Catalog's authority.

        Inventory is Catalog-owned (the Product/ProductVariant stock columns),
        so ERP never queries those ORM models through its own session.  The
        ``db`` argument is intentionally ignored in split deployments and the
        remote RPC is the only production path.
        """
        if self.remote:
            return await self._call(
                "GET", "/internal/catalog/inventory",
                params={"tenant_id": tenant_id, "page": page,
                        "page_size": page_size,
                        "include_inactive": include_inactive})
        raise HTTPException(503, "catalog inventory RPC unavailable")

    async def tenant_inventory(self, tenant_id: str, *, page: int = 1,
                               page_size: int = 100,
                               include_inactive: bool = False,
                               db=None) -> dict:
        """Compatibility alias for callers that name reads by tenant."""
        return await self.inventory_page(
            tenant_id, page=page, page_size=page_size,
            include_inactive=include_inactive, db=db)

    async def list_inventory(self, tenant_id: str, *, page: int = 1,
                             page_size: int = 100,
                             include_inactive: bool = False,
                             db=None) -> dict:
        return await self.inventory_page(
            tenant_id, page=page, page_size=page_size,
            include_inactive=include_inactive, db=db)

    async def product(self, *, tenant_id: str, product_id: str,
                      db=None) -> dict | None:
        """Return one tenant-owned product snapshot without leaking ORM rows."""
        products = await self.products_brief([product_id], db=db)
        row = products.get(product_id)
        if row is None or getattr(row, "tenant_id", "") != tenant_id:
            return None
        return vars(row)

    async def delete_product(self, *, tenant_id: str, product_id: str,
                             operation_id: str = "", db=None) -> dict:
        """Compensate a product created by an aborted cross-service saga."""
        if not self.remote:
            raise HTTPException(503, "catalog RPC unavailable")
        return await self._call(
            "DELETE", f"/internal/catalog/products/{product_id}",
            params={"tenant_id": tenant_id,
                    "operation_id": operation_id})

    async def variants(self, *, tenant_id: str, product_ids: list[str],
                       include_inactive: bool = True, db=None) -> list[dict]:
        payload = {"tenant_id": tenant_id, "product_ids": product_ids,
                   "include_inactive": include_inactive}
        if self.remote:
            data = await self._call("POST", "/internal/catalog/variants/list",
                                    json=payload)
            return data.get("variants", [])
        if db is None:
            raise HTTPException(503, "catalog variant RPC unavailable")
        raise HTTPException(503, "service RPC unavailable")
        data = await variants_list(VariantsListIn(**payload), db)
        return data.get("variants", [])

    async def variant(self, *, tenant_id: str, variant_id: str, db=None) -> dict:
        if not self.remote:
            raise HTTPException(503, "catalog RPC unavailable")
        data = await self._call("GET", f"/internal/catalog/variants/{variant_id}",
                                params={"tenant_id": tenant_id})
        return data["variant"]

    async def create_variant(self, *, tenant_id: str, product_id: str,
                             payload: dict, db=None) -> dict:
        body = {**payload, "tenant_id": tenant_id}
        if self.remote:
            return await self._call(
                "POST", f"/internal/catalog/products/{product_id}/variants",
                json=body)
        if db is None:
            raise HTTPException(503, "catalog variant RPC unavailable")
        raise HTTPException(503, "service RPC unavailable")
        return await variant_create(product_id, VariantCreateIn(**body), db)

    async def update_variant_schema(self, *, tenant_id: str, product_id: str, payload: dict) -> dict:
        if self.remote:
            return await self._call("POST", f"/internal/catalog/products/{product_id}/variant-schema",
                                    json={**payload, "tenant_id": tenant_id})
        raise HTTPException(503, "catalog variant RPC unavailable")

    async def create_variant_matrix(self, *, tenant_id: str, product_id: str,
                                    option_names: list[str], variants: list[dict],
                                    db=None) -> dict:
        body = {"tenant_id": tenant_id, "option_names": option_names,
                "variants": variants}
        if self.remote:
            return await self._call(
                "POST", f"/internal/catalog/products/{product_id}/variants/matrix",
                json=body)
        raise HTTPException(503, "catalog variant RPC unavailable")

    async def update_variant(self, *, tenant_id: str, product_id: str,
                             variant_id: str, payload: dict, db=None) -> dict:
        body = {**payload, "tenant_id": tenant_id}
        if self.remote:
            return await self._call(
                "PUT", f"/internal/catalog/products/{product_id}/variants/{variant_id}",
                json=body)
        if db is None:
            raise HTTPException(503, "catalog variant RPC unavailable")
        raise HTTPException(503, "service RPC unavailable")
        return await variant_update(
            product_id, variant_id, VariantUpdateIn(**body), db)

    async def delete_variant(self, *, tenant_id: str, product_id: str,
                             variant_id: str, db=None) -> dict:
        if self.remote:
            return await self._call(
                "DELETE",
                f"/internal/catalog/products/{product_id}/variants/{variant_id}",
                params={"tenant_id": tenant_id})
        if db is None:
            raise HTTPException(503, "catalog variant RPC unavailable")
        raise HTTPException(503, "service RPC unavailable")
        return await variant_delete(product_id, variant_id, tenant_id, db)

    async def product_stats(self, *, tenant_id: str, db=None) -> dict:
        if self.remote:
            return await self._call("GET", "/internal/catalog/products/stats",
                                    params={"tenant_id": tenant_id})
        if db is None:
            raise HTTPException(503, "catalog stats RPC unavailable")
        raise HTTPException(503, "service RPC unavailable")
        return await product_stats(tenant_id, db)

    async def low_stock(self, *, tenant_id: str, limit: int = 200,
                        db=None) -> dict:
        if self.remote:
            return await self._call("GET", "/internal/catalog/products/low-stock",
                                    params={"tenant_id": tenant_id, "limit": limit})
        if db is None:
            raise HTTPException(503, "catalog low-stock RPC unavailable")
        raise HTTPException(503, "service RPC unavailable")
        return await low_stock_products(tenant_id, limit, db)

    async def shipping_zone_references(self, *, tenant_id: str,
                                       zone_id: str) -> dict:
        """Ask Catalog whether an Order-owned zone is still in use."""
        if not self.remote:
            raise HTTPException(503, "catalog RPC unavailable")
        return await self._call(
            "GET", f"/internal/catalog/shipping-zones/{zone_id}/references",
            params={"tenant_id": tenant_id})

    async def adjust_stock_delta(self, *, tenant_id: str, product_id: str,
                           variant_id: str = "", delta: int,
                           reason: str = "", ref_id: str = "",
                           fulfill_reserved: bool = False,
                           db=None) -> dict:
        """Idempotent catalog stock adjustment used by ERP fulfillment.

        In a split deployment Catalog is the source of truth.  ERP callers
        must treat 503 as retryable and never fake success locally.
        """
        if delta == 0:
            return {"ok": True, "deduplicated": True}
        payload = {"tenant_id": tenant_id,
                   "lines": [{"product_id": product_id,
                               "variant_id": variant_id,
                               "qty": abs(delta)}],
                   "release": delta > 0,
                   "fulfill_reserved": fulfill_reserved,
                   "inventory_delta": not fulfill_reserved,
                   "idempotency_key": ref_id}
        if self.remote:
            return await self._call("POST", "/internal/catalog/stock/adjust",
                                    json=payload)
        if db is None:
            raise HTTPException(503, "catalog stock RPC unavailable")
        return await adjust_stock_local(
            db, tenant_id, payload["lines"], release=payload["release"],
            fulfill_reserved=fulfill_reserved)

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
        raise HTTPException(503, "catalog RPC unavailable")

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
        raise HTTPException(503, "catalog RPC unavailable")

    async def fx_rates(self, db=None) -> dict[str, float]:
        if self.remote:
            data = await self._call("GET", "/internal/catalog/fx-rates")
            return {str(k).upper(): float(v) for k, v in data.get("rates", {}).items()}
        raise HTTPException(503, "catalog RPC unavailable")

    async def zone_price(self, product_id: str, zone_id: str, db=None):
        if self.remote:
            data = await self._call("GET", "/internal/catalog/zone-price",
                                    params={"product_id": product_id, "zone_id": zone_id})
            return ns(data.get("price"))
        raise HTTPException(503, "catalog RPC unavailable")

    async def rating_summary(self, product_ids: list[str], db=None) -> dict:
        if not product_ids:
            return {}
        if self.remote:
            data = await self._call("POST", "/internal/catalog/rating-summary",
                                    json={"product_ids": product_ids})
            return data.get("ratings", {})
        raise HTTPException(503, "catalog RPC unavailable")

    async def products_search(self, tenant_id: str, *, query: str = "", db=None):
        if self.remote:
            data = await self._call("GET", "/internal/catalog/products-search",
                                    params={"tenant_id": tenant_id, "query": query})
            return {p["id"]: ns(p) for p in data.get("products", [])}
        raise HTTPException(503, "catalog RPC unavailable")

    async def bundle_lines(self, product_id: str, quantity: int, *,
                           tenant_id: str, db=None) -> list[dict]:
        """读取捆绑定义并校验子件库存，订单域不直查 catalog 表。"""
        payload = {"product_id": product_id, "quantity": quantity,
                   "tenant_id": tenant_id}
        if self.remote:
            data = await self._call("POST", "/internal/catalog/bundle-lines",
                                    json=payload)
            return data.get("lines", [])
        raise HTTPException(503, "catalog RPC unavailable")

    async def bundle_snapshot(self, product_id: str, quantity: int, *,
                              tenant_id: str, db=None) -> dict:
        """读取订单报价需要的完整、只读 bundle 版本快照。

        ``bundle_lines`` is retained for older stock-only callers.  Quote and
        checkout use this method so the parent version, composition digest,
        and concrete child SKU/price facts cross the Catalog boundary
        together instead of being reconstructed by Order.
        """
        payload = {"product_id": product_id, "quantity": quantity,
                   "tenant_id": tenant_id}
        if self.remote:
            data = await self._call("POST", "/internal/catalog/bundle-lines",
                                    json=payload)
            return {
                "parent_id": (data.get("bundle") or {}).get("parent_id", product_id),
                "bundle_version": (data.get("bundle") or {}).get("bundle_version"),
                "composition_version": (data.get("bundle") or {}).get("composition_version"),
                "components": list((data.get("bundle") or {}).get("components") or []),
                "lines": list(data.get("lines") or []),
            }
        raise HTTPException(503, "catalog RPC unavailable")

    async def adjust_stock(self, lines: list[dict], *, tenant_id: str,
                           release: bool = False,
                           idempotency_key: str = "", db=None) -> StockAdjustResult:
        """扣减（或回补）库存，整批原子成功/失败；False = 库存不足。

        lines: [{"product_id", "variant_id"("" 表示主档), "qty"}]

        单库模式挂在调用方事务里（由调用方 commit，与下单同生共死）；
        分库模式在 catalog 侧独立提交，幂等键防支付回调重放重复扣减，
        调用方失败时必须以 release=True 补偿。
        """
        payload = {"tenant_id": tenant_id, "lines": lines, "release": release,
                   "idempotency_key": idempotency_key}
        if self.remote:
            data = await self._call("POST", "/internal/catalog/stock/adjust",
                                    json=payload)
            return StockAdjustResult(data)
        if db is not None:
            return StockAdjustResult(await adjust_stock_local(
                db, tenant_id, lines, release=release))
        from thor.core.db import session_maker
        from thor.core.db_bindings import CATALOG
        async with session_maker(CATALOG)() as local_db:
            result = await adjust_stock_local(
                local_db, tenant_id, lines, release=release)
            if result.get("ok"):
                await local_db.commit()
            else:
                await local_db.rollback()
            return StockAdjustResult(result)

    async def swap_stock(self, *, tenant_id: str,
                         release_lines: list[dict],
                         deduct_lines: list[dict],
                         idempotency_key: str,
                         db=None) -> StockAdjustResult:
        """Atomically release one reservation and reserve its replacement.

        A replacement cannot safely be implemented as ``release`` followed by
        ``adjust``: a crash (or a concurrent checkout) between those calls can
        leave stock in the wrong state.  Catalog owns this small two-sided
        transaction and commits both sides under one durable idempotency
        receipt.  This client deliberately exposes only the authenticated
        Catalog RPC; without a Catalog service URL it fails closed.
        """
        if not idempotency_key:
            raise HTTPException(422, "stock swap idempotency key is required")
        payload = {"tenant_id": tenant_id,
                   "release_lines": release_lines,
                   "deduct_lines": deduct_lines,
                   "idempotency_key": idempotency_key}
        if self.remote:
            return StockAdjustResult(await self._call(
                "POST", "/internal/catalog/stock/swap", json=payload))
        if db is None:
            raise HTTPException(503, "catalog stock RPC unavailable")
        raise HTTPException(503, "catalog stock RPC unavailable")

    async def enqueue_review_invites(self, order: dict, items: list[dict],
                                     db=None) -> int:
        payload = {"order": order, "items": items}
        if self.remote:
            data = await self._call("POST", "/internal/catalog/review-invites",
                                    json=payload)
            return int(data.get("written", 0))
        raise HTTPException(503, "catalog RPC unavailable")


class OrderClient(ServiceClient):
    """交易域（orders / order_items）。"""

    url_setting = "ORDER_SERVICE_URL"

    async def product_has_open_orders(self, product_id: str) -> bool:
        """Whether an ORDER-owned open order still references a SKU.

        Catalog uses this as a deletion guard.  The check deliberately has no
        ORM fallback: the order database is the authority for order lifetime,
        and an unavailable Order service must prevent destructive deletion.
        """
        if not self.remote:
            raise HTTPException(503, "order RPC unavailable")
        data = await self._call(
            "GET", f"/internal/orders/products/{product_id}/open-orders")
        return bool(data.get("has_open_orders"))

    async def variant_has_open_orders(self, variant_id: str) -> bool:
        """Whether an ORDER-owned open order still references a SKU.

        Catalog uses this as a deletion guard.  The check deliberately has no
        ORM fallback: the order database is the authority for order lifetime,
        and an unavailable Order service must prevent destructive deletion.
        """
        if not self.remote:
            raise HTTPException(503, "order RPC unavailable")
        data = await self._call(
            "GET", f"/internal/orders/variants/{variant_id}/open-orders")
        return bool(data.get("has_open_orders"))

    async def claim_webhook_event(self, *, provider: str, event_id: str,
                                  event_type: str = "") -> bool:
        if not self.remote:
            raise HTTPException(503, "order RPC unavailable")
        data = await self._call("POST", "/internal/orders/webhook-events/claim",
                                json={"provider": provider,
                                      "event_id": event_id,
                                      "event_type": event_type})
        return bool(data.get("claimed"))

    async def poll_tracking(self) -> int:
        if not self.remote:
            raise HTTPException(503, "order RPC unavailable")
        data = await self._call("POST", "/internal/orders/maintenance/poll-tracking")
        return int(data.get("updated", 0))

    async def stripe_webhook(self, payload: bytes, signature: str) -> tuple[int, str]:
        if not self.remote:
            raise HTTPException(503, "order RPC unavailable")
        try:
            async with httpx.AsyncClient(
                    timeout=_STRIPE_WEBHOOK_TIMEOUT) as client:
                response = await client.post(
                    f"{self.base_url}/internal/orders/payment/stripe-webhook",
                    content=payload,
                    headers={"X-Internal-Token": settings.INTERNAL_TOKEN,
                             "stripe-signature": signature,
                             "content-type": "application/json"})
        except httpx.HTTPError as exc:
            raise HTTPException(503, "order RPC unavailable") from exc
        return response.status_code, response.text

    async def confirm_payment(self, order_no: str, payment_ref: str,
                              *, tenant_id: str = "", db=None) -> bool:
        """Confirm a shop payment inside the ORDER service.

        ``tenant_id`` is optional for legacy webhook payloads which only carry
        the order number; when supplied the ORDER service enforces ownership.
        There is deliberately no local implementation fallback in a split
        deployment: a missing ORDER RPC is a 503, never a platform-DB write.
        """
        payload = {"order_no": order_no, "payment_ref": payment_ref,
                   "tenant_id": tenant_id}
        if self.remote:
            data = await self._call("POST", "/internal/orders/payment/confirm",
                                    json=payload)
            return bool(data.get("found"))
        if not _local_compat_allowed(db):
            raise HTTPException(503, "order RPC unavailable")
        raise HTTPException(503, "service RPC unavailable")
        return bool(await confirm_shop_order(db, order_no, payment_ref))

    async def reconcile_refund(self, payment_ref: str, amount_refunded: int = 0,
                               amount_total: int = 0, *, tenant_id: str = "",
                               db=None) -> str:
        payload = {"payment_ref": payment_ref,
                   "amount_refunded": amount_refunded,
                   "amount_total": amount_total, "tenant_id": tenant_id}
        if self.remote:
            data = await self._call("POST", "/internal/orders/payment/refund",
                                    json=payload)
            return str(data.get("order_no") or "")
        if not _local_compat_allowed(db):
            raise HTTPException(503, "order RPC unavailable")
        raise HTTPException(503, "service RPC unavailable")
        return await reconcile_stripe_refund(db, payment_ref, amount_refunded,
                                             amount_total)

    async def notify_dispute(self, payment_ref: str, dispute_id: str,
                             reason: str, *, tenant_id: str = "", db=None) -> bool:
        payload = {"payment_ref": payment_ref, "dispute_id": dispute_id,
                   "reason": reason, "tenant_id": tenant_id}
        if self.remote:
            data = await self._call("POST", "/internal/orders/payment/dispute",
                                    json=payload)
            return bool(data.get("found"))
        if not _local_compat_allowed(db):
            raise HTTPException(503, "order RPC unavailable")
        raise HTTPException(503, "service RPC unavailable")
        return bool(await notify_stripe_dispute(db, payment_ref, dispute_id, reason))

    async def cancel_unpaid(self, *, cutoff: str, db=None) -> dict:
        """Run the payment-timeout scanner in the ORDER service."""
        if self.remote:
            return await self._call("POST", "/internal/orders/maintenance/cancel-unpaid",
                                    json={"cutoff": cutoff})
        if not _local_compat_allowed(db):
            raise HTTPException(503, "order RPC unavailable")
        raise HTTPException(503, "service RPC unavailable")
        return await cancel_unpaid(db, cutoff)

    async def promo_rules(self, tenant_id: str, db=None) -> list[dict]:
        """List order-owned promotion rules as value DTOs."""
        if self.remote:
            data = await self._call("GET", "/internal/orders/promo-rules",
                                    params={"tenant_id": tenant_id})
            return data.get("rules", [])
        raise HTTPException(503, "order RPC unavailable")

    async def create_promo_rule(self, payload: dict, db=None) -> dict:
        payload = dict(payload)
        for key in ("starts_at", "ends_at"):
            value = payload.get(key)
            if value is not None and hasattr(value, "isoformat"):
                payload[key] = value.isoformat()
        if self.remote:
            return await self._call("POST", "/internal/orders/promo-rules",
                                    json=payload)
        if not _local_compat_allowed(db):
            raise HTTPException(503, "order RPC unavailable")
        raise HTTPException(503, "service RPC unavailable")
        return await create_promo_rule(PromoRuleIn(**payload), db=db)

    async def set_promo_active(self, rule_id: str, tenant_id: str,
                               active: bool, db=None) -> dict | None:
        if self.remote:
            return await self._call("PATCH",
                                    f"/internal/orders/promo-rules/{rule_id}/active",
                                    json={"tenant_id": tenant_id, "active": active})
        if not _local_compat_allowed(db):
            raise HTTPException(503, "order RPC unavailable")
        raise HTTPException(503, "service RPC unavailable")
        try:
            return await set_promo_active(
                rule_id, PromoActiveIn(tenant_id=tenant_id, active=active), db=db)
        except HTTPException as exc:
            if exc.status_code == 404:
                return None
            raise

    async def update_promo_rule(self, rule_id: str, payload: dict,
                                db=None) -> dict | None:
        if self.remote:
            return await self._call(
                "PUT", f"/internal/orders/promo-rules/{rule_id}",
                json=dict(payload))
        if not _local_compat_allowed(db):
            raise HTTPException(503, "order RPC unavailable")
        raise HTTPException(503, "service RPC unavailable")

    async def tenant_orders(self, tenant_id: str, *, since=None,
                            limit: int = 50, db=None) -> list[dict]:
        """Return order snapshots owned by ``tenant_id``.

        ERP must never fall back to ORDER ORM.  The monolith therefore has the
        same explicit contract as a split deployment: the order service must
        expose ``/internal/orders/tenant-orders``; missing RPC is a 503.
        """
        if not self.remote:
            raise HTTPException(503, "order RPC unavailable")
        params = {"tenant_id": tenant_id, "limit": limit}
        if since is not None:
            params["since"] = since.isoformat()
        data = await self._call("GET", "/internal/orders/tenant-orders",
                                params=params)
        return data.get("orders", [])

    async def delivered_items(self, user_id: str, db=None) -> list[dict]:
        """已妥投订单的行清单（评价资格的数据源），含所属订单号。"""
        if self.remote:
            data = await self._call(
                "GET", f"/internal/orders/delivered-items/{user_id}")
            return data["items"]
        raise HTTPException(503, "order RPC unavailable")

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
        raise HTTPException(503, "order RPC unavailable")

    async def order_nos(self, order_ids: list[str], db=None) -> dict[str, str]:
        """批量取订单号 {order_id: order_no}（工单列表展示用）。"""
        ids = [i for i in dict.fromkeys(order_ids) if i]
        if not ids:
            return {}
        if self.remote:
            data = await self._call("POST", "/internal/orders/order-nos",
                                    json={"order_ids": ids})
            return data["order_nos"]
        raise HTTPException(503, "order RPC unavailable")

    async def market_zone(self, *, tenant_id: str, product_zone_id: str = "",
                          country: str = "", zone_id: str = "",
                          db=None):
        """Resolve the Order-owned shipping zone used for storefront pricing."""
        if not self.remote:
            raise HTTPException(503, "order RPC unavailable")
        data = await self._call("GET", "/internal/orders/market-zone", params={
            "tenant_id": tenant_id,
            "product_zone_id": product_zone_id,
            "country": country,
            "zone_id": zone_id,
        })
        return ns(data.get("zone"))

    async def tax_rule(self, *, tenant_id: str, country: str = "", db=None):
        """Return the exact-or-fallback active Order-owned tax rule DTO."""
        if not self.remote:
            raise HTTPException(503, "order RPC unavailable")
        data = await self._call("GET", "/internal/orders/tax-rule", params={
            "tenant_id": tenant_id, "country": country,
        })
        return ns(data.get("rule"))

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
        raise HTTPException(503, "order RPC unavailable")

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
        raise HTTPException(503, "order RPC unavailable")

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
        raise HTTPException(503, "order RPC unavailable")


# ---------- 快照序列化（本地直查与 /internal 端点共用同一形状） ----------

def product_snapshot(p) -> dict:
    return {"id": p.id, "tenant_id": p.tenant_id, "name": p.name,
            "description": p.description, "image_url": p.image_url,
            "price_cents": p.price_cents, "currency": p.currency,
            "stock": p.stock, "weight_g": p.weight_g,
            "hs_code": getattr(p, "hs_code", None),
            "country_of_origin": getattr(p, "country_of_origin", None),
            "reserved_stock": getattr(p, "reserved_stock", 0) or 0,
            "safety_stock": getattr(p, "safety_stock", 0) or 0,
            "option_names": getattr(p, "option_names", None) or [],
            "category_id": getattr(p, "category_id", "") or "",
            "zone_id": p.zone_id, "active": p.active,
            "payment_provider": getattr(p, "payment_provider", "waffo"),
            "product_kind": getattr(p, "product_kind", "simple"),
            "bundle_version": int(getattr(p, "bundle_version", 1) or 1),
            "sale_policy": getattr(p, "sale_policy", None) or {},
            "sale_review": getattr(p, "sale_review", None) or {},
            "preorder_reserved": getattr(p, "preorder_reserved", 0) or 0,
            "waffo_product_id": p.waffo_product_id,
            "names": getattr(p, "names", None) or {},
            "descriptions": getattr(p, "descriptions", None) or {},
            "compliance_required": bool(getattr(p, "compliance_required", False)),
            "battery": bool(getattr(p, "battery", False)),
            "certifications": getattr(p, "certifications", None) or []}


def variant_snapshot(v) -> dict:
    return {"id": v.id, "tenant_id": v.tenant_id,
            "product_id": v.product_id, "sku": v.sku, "barcode": getattr(v, "barcode", "") or "",
            "options": v.options or {}, "price_cents": v.price_cents,
            "stock": v.stock, "weight_g": v.weight_g,
            "reserved_stock": getattr(v, "reserved_stock", 0) or 0,
            "safety_stock": getattr(v, "safety_stock", 0) or 0,
            "image_url": v.image_url, "active": v.active,
            "sort_order": v.sort_order}


def order_brief_snapshot(o) -> dict:
    return {"id": o.id, "order_no": o.order_no, "tenant_id": o.tenant_id,
            "user_id": o.user_id or "",
            "seller_tenant_id": o.seller_tenant_id or o.tenant_id,
            "total_cents": o.total_cents, "currency": o.currency,
            "guest_email": getattr(o, "guest_email", "") or "",
            "status": o.status}


def order_item_snapshot(it) -> dict:
    return {"order_item_id": it.id, "order_id": it.order_id,
            "product_id": it.product_id,
            "variant_id": getattr(it, "variant_id", "") or "",
            "variant_sku": getattr(it, "variant_sku", "") or "",
            "variant_label": getattr(it, "variant_label", "") or "",
            "product_name": it.product_name, "qty": it.qty}


def promo_rule_snapshot(rule) -> dict:
    return {"id": rule.id, "tenant_id": rule.tenant_id,
            "name": rule.name, "kind": rule.kind,
            "payload": rule.payload or {}, "stack_group": rule.stack_group,
            "exclusive": bool(rule.exclusive),
            "starts_at": rule.starts_at.isoformat() if rule.starts_at else None,
            "ends_at": rule.ends_at.isoformat() if rule.ends_at else None,
            "priority": rule.priority, "active": bool(rule.active),
            "created_at": rule.created_at.isoformat()}


async def adjust_stock_local(db, tenant_id: str, lines: list[dict], *, release: bool,
                             fulfill_reserved: bool = False) -> dict:
    """整批库存增减（单库路径 / catalog /internal 端点共用）。

    扣减用 `stock >= qty` 条件更新：任何一行不满足即整批失败（不 commit，
    事务归调用方管——单库模式与下单同事务，端点模式由端点自己包事务）。
    """
    raise HTTPException(503, "catalog stock RPC unavailable")


platform_client = PlatformClient()
agent_client = AgentClient()
catalog_client = CatalogClient()
order_client = OrderClient()


class SupportClient(ServiceClient):
    """Support-domain maintenance RPCs; callers receive counts, not ORM rows."""

    url_setting = "SUPPORT_SERVICE_URL"

    async def scan_sla_breaches(self, *, now: str, tenant_id: str = "",
                                db=None) -> int:
        payload = {"now": now, "tenant_id": tenant_id}
        if self.remote:
            data = await self._call("POST", "/internal/support/maintenance/sla-breaches",
                                    json=payload)
            return int(data.get("marked", 0))
        if not settings.DB_ALLOW_SHARED_FALLBACK:
            raise HTTPException(503, "support RPC unavailable")
        raise HTTPException(503, "service RPC unavailable")
        return int(await scan_sla_breaches(db, now=now, tenant_id=tenant_id))


support_client = SupportClient()
