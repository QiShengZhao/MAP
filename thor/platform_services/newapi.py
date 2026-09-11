"""New-API 模型网关客户端：管理员鉴权、租户令牌、用量日志、模型列表。

New-API（one-api 衍生）管理 API：
- POST /api/user/login  {username,password} -> access_token
- GET  /api/token/             令牌列表（key 为掩码）
- POST /api/token/             创建令牌（响应不含 key，服务端自行生成）
- PUT  /api/token/             更新令牌（model_limits 为逗号分隔字符串）
- GET  /api/log/?p=&page_size=&start_timestamp=&end_timestamp=&token_name=
      用量日志（created_at 为毫秒时间戳）
- GET  /api/models             渠道模型列表

完整令牌 key 仅存于 new-api 数据库（sqlite 明文）：通过只读挂载的
/data 卷直读（NEWAPI_DB_PATH，默认 /newapi-data/one-api.db）。
"""
import asyncio
import logging
import os
import sqlite3
import time

import httpx

from thor_platform.config import settings

log = logging.getLogger("newapi")


class NewApiError(Exception):
    pass


class NewApiClient:
    """管理员态客户端；令牌由实例内缓存，过期自动重登。"""

    def __init__(self, base_url: str = "", username: str = "",
                 password: str = ""):
        self.base_url = (base_url or settings.NEWAPI_BASE_URL).rstrip("/")
        self.username = username or settings.NEWAPI_ADMIN_USERNAME
        self.password = password or settings.NEWAPI_ADMIN_PASSWORD
        self._token: str = ""
        self._token_until: float = 0.0
        self._lock = asyncio.Lock()

    @property
    def enabled(self) -> bool:
        return bool(self.base_url and self.password)

    async def _login(self) -> str:
        if self._token and time.monotonic() < self._token_until:
            return self._token
        async with self._lock:
            if self._token and time.monotonic() < self._token_until:
                return self._token
            async with httpx.AsyncClient(timeout=15) as cli:
                r = await cli.post(f"{self.base_url}/api/user/login",
                                   json={"username": self.username,
                                         "password": self.password})
                if r.status_code != 200:
                    raise NewApiError(f"new-api login failed: {r.status_code} "
                                      f"{r.text[:200]}")
                data = r.json().get("data") or {}
                token = data.get("access_token") or data.get("token") or ""
                if not token:
                    raise NewApiError(f"new-api login: no access_token "
                                      f"({r.text[:200]})")
                self._token = token
                self._token_until = time.monotonic() + 3600  # 1h 内复用
                return token

    async def _req(self, method: str, path: str, **kw) -> dict:
        token = await self._login()
        async with httpx.AsyncClient(timeout=30) as cli:
            r = await cli.request(method, f"{self.base_url}{path}",
                                  headers={"Authorization": f"Bearer {token}"},
                                  **kw)
            if r.status_code >= 400:
                raise NewApiError(f"new-api {method} {path}: "
                                  f"{r.status_code} {r.text[:300]}")
            body = r.json()
            if body.get("success") is False:
                raise NewApiError(f"new-api {path}: {body.get('message', '')} "
                                  f"{r.text[:300]}")
            return body.get("data") if isinstance(body, dict) else body

    # ---------- 令牌 ----------
    async def list_tokens(self) -> list:
        data = await self._req("GET", "/api/token/")
        return data.get("items") or [] if isinstance(data, dict) else []

    async def create_token(self, name: str, model_limits: list[str],
                           unlimited: bool = True) -> dict:
        body = {"name": name, "unlimited_quota": unlimited,
                "model_limits_enabled": bool(model_limits),
                "model_limits": ",".join(model_limits)
                    if model_limits else "",
                "expired_time": -1}
        return await self._req("POST", "/api/token/", json=body)

    async def update_token(self, token_id: int, model_limits: list[str]) -> dict:
        body = {"id": token_id, "model_limits_enabled": bool(model_limits),
                "model_limits": ",".join(model_limits) if model_limits else ""}
        return await self._req("PUT", f"/api/token/", json=body)

    def _db_full_key(self, name: str) -> str:
        """从只读挂载的 new-api sqlite 库读完整令牌 key（列表接口仅返掩码）。"""
        path = os.getenv("NEWAPI_DB_PATH", "/newapi-data/one-api.db")
        if not os.path.exists(path):
            return ""
        try:
            conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5)
            row = conn.execute(
                "SELECT key FROM tokens WHERE name = ? AND deleted_at IS NULL",
                (name,)).fetchone()
            conn.close()
            return row[0] if row else ""
        except Exception:
            log.exception("read new-api sqlite token key failed")
            return ""

    async def ensure_tenant_token(self, tenant_id: str,
                                  model_limits: list[str]) -> dict:
        """按 name 查租户令牌，不存在则创建；返回 {"id","key"}。
        key 优先从 sqlite 直读（API 列表仅返掩码）。"""
        name = f"MAP-TENANT:{tenant_id}"
        token_id = ""
        for t in await self.list_tokens():
            if t.get("name") == name:
                token_id = str(t.get("id", ""))
                break
        if not token_id:
            created = await self.create_token(name, model_limits) or {}
            token_id = str(created.get("id", ""))
            if not token_id:   # 创建响应不含 id 时回查
                for t in await self.list_tokens():
                    if t.get("name") == name:
                        token_id = str(t.get("id", ""))
                        break
        key = self._db_full_key(name)
        return {"id": token_id, "key": key}

    # ---------- 用量日志 ----------
    async def list_logs(self, start_ts_ms: int, end_ts_ms: int,
                        page_size: int = 100) -> list:
        """分页拉取全部增量日志（按 created_at 升序）。"""
        out: list = []
        page = 1
        while True:
            data = await self._req(
                "GET", "/api/log/",
                params={"p": page, "page_size": page_size,
                        "start_timestamp": start_ts_ms,
                        "end_timestamp": end_ts_ms})
            items = data.get("items") if isinstance(data, dict) else data
            if not items:
                break
            out.extend(items)
            total = data.get("total") if isinstance(data, dict) else 0
            if len(out) >= int(total or 0) or len(items) < page_size:
                break
            page += 1
        return out

    # ---------- 模型与状态 ----------
    async def list_models(self) -> list:
        data = await self._req("GET", "/api/models")
        return data.get("data") or [] if isinstance(data, dict) else []

    async def status(self) -> dict:
        token = await self._login()
        async with httpx.AsyncClient(timeout=15) as cli:
            r = await cli.get(f"{self.base_url}/api/status",
                              headers={"Authorization": f"Bearer {token}"})
            return r.json() if r.status_code == 200 else {}


_client: NewApiClient | None = None


def get_client() -> NewApiClient:
    """进程内单例（配置为空时保持禁用态）。"""
    global _client
    if _client is None:
        _client = NewApiClient()
    return _client
