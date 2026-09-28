"""Thor-owned Platform/Agent transport; app connectors are registered separately."""
from __future__ import annotations

import asyncio
import logging
from types import SimpleNamespace

import httpx
from fastapi import HTTPException
from fastapi.encoders import jsonable_encoder

from thor.core.config import settings
from thor.core.service_credentials import (
    thor_commerce_service_headers, thor_internal_service_headers)

log = logging.getLogger("infra.service_client")


_TIMEOUT = httpx.Timeout(5.0, connect=2.0)
# Platform currently lives on a remote Neon region while the commerce services
# run in HK. A cold TLS/database wake-up is routinely ~6s, so the generic 5s
# budget turns a healthy authoritative read into a false 503. Keep ordinary
# service RPCs tight, but give cross-region identity reads and the outer
# Stripe webhook hop explicit end-to-end budgets.
_PLATFORM_TIMEOUT = httpx.Timeout(10.0, connect=2.0)
_READ_RETRY_DELAY = 0.2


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

    def _credential_headers(self) -> dict[str, str]:
        return thor_internal_service_headers()

    async def _call(self, method: str, path: str, **kw) -> dict:
        """HTTP RPC；4xx 原样透传（对方已给出语义），5xx/网络错误归一为 503。

        跨服务调用失败必须显式失败，不能静默降级——扣库存这类写操作
        「假装成功」比拒绝服务危险得多。
        """
        if not self.remote:
            raise HTTPException(503, "upstream service URL unavailable")
        url = f"{self.base_url}{path}"
        credentials = self._credential_headers()
        headers = httpx.Headers(kw.pop("headers", {}) or {})
        if "x-internal-token" in headers or "x-service-identity" in headers:
            raise HTTPException(403, "caller service credential override denied")
        headers.update(credentials)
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
                async with httpx.AsyncClient(timeout=self.request_timeout, trust_env=False) as client:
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


class CommerceConnectorClient(ServiceClient):
    """Registered Thor→Commerce HTTP adapter with no Thor internal authority."""

    def _credential_headers(self) -> dict[str, str]:
        return thor_commerce_service_headers()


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


platform_client = PlatformClient()
agent_client = AgentClient()
