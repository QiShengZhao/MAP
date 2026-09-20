"""Nacos 服务注册辅助 —— 供各微服务 lifespan 统一调用。

用法（微服务 main.py）：
    from thor.platform.infra.nacos_registry import register_app, deregister_app

    @asynccontextmanager
    async def lifespan(app):
        reg = register_app(app, "shop-catalog", port=8010)   # 可选传 app 名
        yield
        deregister_app(reg)
"""
from __future__ import annotations

import logging

from thor_platform.config import settings

log = logging.getLogger("nacos.registry")


def _service_name(default: str) -> str:
    """取 NACOS_SERVICE_NAME 或按 ENV 推导默认名。"""
    name = (settings.NACOS_SERVICE_NAME or "").strip()
    return name or default


def register_app(app, default_name: str, port: int,
                 metadata: dict | None = None):
    """注册 FastAPI 应用到 Nacos（NACOS_ENABLED=true 时生效）。

    返回注册句柄（含 NacosClient），供 deregister_app 使用；未启用时返回 None。
    """
    if not settings.NACOS_ENABLED:
        log.info("nacos disabled, skip register %s", default_name)
        return None
    try:
        from thor_platform.nacos_client import NacosClient
        name = _service_name(default_name)
        ip = settings.NACOS_IP.strip() or NacosClient.local_ip()
        meta = dict(metadata or {})
        meta.setdefault("app", name)
        meta.setdefault("version", getattr(app, "version", "1.0.0"))
        nc = NacosClient(
            server=settings.NACOS_SERVER,
            namespace=settings.NACOS_NAMESPACE,
            username=settings.NACOS_USERNAME,
            password=settings.NACOS_PASSWORD,
        )
        if nc.register_service(name, ip, port, metadata=meta,
                               group=settings.NACOS_GROUP):
            return {"client": nc, "name": name, "ip": ip, "port": port}
        nc.close()
        return None
    except Exception as e:
        log.warning("nacos register %s failed (non-fatal): %s", default_name, e)
        return None


def deregister_app(handle) -> None:
    """注销并关闭心跳。handle 为 None（未启用）时静默。"""
    if not handle:
        return
    try:
        nc = handle["client"]
        nc.deregister_service(handle["name"], handle["ip"], handle["port"],
                              group=settings.NACOS_GROUP)
        nc.close()
    except Exception as e:
        log.warning("nacos deregister failed (non-fatal): %s", e)
