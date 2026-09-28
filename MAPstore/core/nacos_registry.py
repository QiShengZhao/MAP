"""Commerce service registration helpers for FastAPI application lifespans."""
from __future__ import annotations

import logging
from typing import Any

from MAPstore.core.config import settings
from MAPstore.core.nacos_client import NacosClient

log = logging.getLogger("commerce.nacos.registry")


def register_app(app, default_name: str, port: int,
                 metadata: dict[str, Any] | None = None):
    """Register a Commerce app when its dedicated Nacos switch is enabled."""
    if not settings.NACOS_ENABLED:
        log.info("Commerce Nacos disabled; skip registration for %s", default_name)
        return None
    client = None
    try:
        name = (settings.NACOS_SERVICE_NAME or "").strip() or default_name
        ip = settings.NACOS_IP.strip() or NacosClient.local_ip()
        app_metadata = dict(metadata or {})
        app_metadata.setdefault("app", name)
        app_metadata.setdefault("version", getattr(app, "version", "1.0.0"))
        client = NacosClient(
            server=settings.NACOS_SERVER,
            namespace=settings.NACOS_NAMESPACE,
            username=settings.NACOS_USERNAME,
            password=settings.NACOS_PASSWORD,
        )
        if client.register_service(
                name, ip, port, metadata=app_metadata,
                group=settings.NACOS_GROUP):
            return {"client": client, "name": name, "ip": ip, "port": port}
        client.close()
    except Exception:  # noqa: BLE001 - service discovery is best-effort by contract
        log.warning("Commerce Nacos registration failed for %s", default_name)
        if client is not None:
            client.close()
    return None


def deregister_app(handle) -> None:
    """Deregister and stop heartbeat for a handle returned by register_app."""
    if not handle:
        return
    client = handle.get("client")
    if client is None:
        return
    try:
        client.deregister_service(
            handle["name"], handle["ip"], handle["port"],
            group=settings.NACOS_GROUP,
        )
    except Exception:  # noqa: BLE001 - shutdown must continue
        log.warning("Commerce Nacos deregistration failed")
    finally:
        client.close()
