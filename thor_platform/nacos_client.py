"""Nacos 客户端 —— 轻量实现（基于 Nacos Open API v1，兼容 v2 服务端）。

职责：
1. 配置中心：拉取 / 发布配置（dataId + group + namespace）
2. 注册中心：服务实例注册 / 心跳续约 / 注销

不引入 nacos-sdk 第三方包，直接使用项目已有的 httpx；失败时静默降级，
保证 Nacos 不可用时服务仍能按本地配置启动（配置中心可选，注册中心尽力而为）。
"""
from __future__ import annotations

import json
import logging
import socket
import threading
import time
from typing import Any

import httpx

log = logging.getLogger("nacos")

# Nacos 命名空间默认 public，空字符串即可
DEFAULT_GROUP = "DEFAULT_GROUP"


class NacosClient:
    """线程安全的 Nacos 客户端。

    用法：
        nc = NacosClient(server="http://nacos:8848", namespace="",
                         username="nacos", password="nacos")
        cfg = nc.get_config("thor-config", "DEFAULT_GROUP")   # 拉取配置
        nc.register_service("shop-catalog", "127.0.0.1", 8010)  # 注册 + 自动心跳
        nc.deregister_service("shop-catalog", "127.0.0.1", 8010)
    """

    def __init__(self, server: str = "http://nacos:8848",
                 namespace: str = "", username: str = "",
                 password: str = "", timeout: float = 3.0):
        self.server = (server or "").rstrip("/")
        self.namespace = namespace or ""
        self._timeout = timeout
        self._client = httpx.Client(timeout=timeout)
        self._token = ""
        self._beat_stop = threading.Event()
        self._beat_thread: threading.Thread | None = None
        self._registered: dict[tuple, dict] = {}   # (service, ip, port) -> meta
        if username and password:
            self._token = self._login(username, password)

    # ------------------------------------------------------------------
    # 内部
    # ------------------------------------------------------------------
    def _login(self, username: str, password: str) -> str:
        try:
            r = self._client.post(f"{self.server}/nacos/v1/auth/login", data={
                "username": username, "password": password})
            data = r.json()
            return data.get("accessToken", "")
        except Exception:
            log.warning("nacos login failed; continuing unauthenticated")
            return ""

    def _params(self, extra: dict | None = None) -> dict:
        p: dict[str, Any] = {"tenant": self.namespace}
        if self._token:
            p["accessToken"] = self._token
        if extra:
            p.update(extra)
        return p

    def _healthy(self) -> bool:
        try:
            r = self._client.get(f"{self.server}/nacos/v1/console/health/liveness",
                                 timeout=2)
            return r.status_code < 500
        except Exception:
            return False

    # ------------------------------------------------------------------
    # 配置中心
    # ------------------------------------------------------------------
    def get_config(self, data_id: str, group: str = DEFAULT_GROUP) -> str | None:
        """拉取配置原文；不存在返回 None。"""
        try:
            r = self._client.get(f"{self.server}/nacos/v1/cs/configs",
                                 params=self._params({"dataId": data_id,
                                                      "group": group}))
            if r.status_code == 200 and r.text:
                return r.text
            return None
        except Exception as e:
            log.warning("nacos get_config(%s) failed: %s", data_id, e)
            return None

    def get_config_json(self, data_id: str,
                        group: str = DEFAULT_GROUP) -> dict | None:
        """拉取 JSON 配置并解析为 dict；失败返回 None。"""
        raw = self.get_config(data_id, group)
        if not raw:
            return None
        try:
            data = json.loads(raw)
            return data if isinstance(data, dict) else None
        except Exception:
            log.warning("nacos config %s is not valid JSON", data_id)
            return None

    def publish_config(self, data_id: str, content: str,
                       group: str = DEFAULT_GROUP) -> bool:
        """发布 / 更新配置（用于初始化配置中心）。"""
        try:
            r = self._client.post(f"{self.server}/nacos/v1/cs/configs",
                                  data=self._params({"dataId": data_id,
                                                     "group": group,
                                                     "content": content}))
            return r.status_code in (200, 201)
        except Exception as e:
            log.warning("nacos publish_config(%s) failed: %s", data_id, e)
            return False

    # ------------------------------------------------------------------
    # 注册中心
    # ------------------------------------------------------------------
    def register_service(self, service_name: str, ip: str, port: int,
                         metadata: dict | None = None,
                         group: str = DEFAULT_GROUP) -> bool:
        """注册实例；成功后自动启动心跳线程。"""
        params = self._params({
            "serviceName": service_name,
            "ip": ip, "port": port, "groupName": group,
            "namespaceId": self.namespace, "healthy": "true",
            "enabled": "true", "weight": 1.0,
        })
        if metadata:
            params["metadata"] = json.dumps(metadata)
        try:
            r = self._client.post(f"{self.server}/nacos/v1/ns/instance",
                                  data=params)
            if r.status_code not in (200, 201):
                log.warning("nacos register %s:%d failed: %d %s",
                            service_name, port, r.status_code, r.text[:200])
                return False
        except Exception as e:
            log.warning("nacos register %s failed: %s", service_name, e)
            return False

        key = (service_name, ip, port)
        self._registered[key] = {"group": group, "start": time.time()}
        self._ensure_beat_thread()
        log.info("nacos registered: %s -> %s:%d", service_name, ip, port)
        return True

    def deregister_service(self, service_name: str, ip: str, port: int,
                           group: str = DEFAULT_GROUP) -> None:
        key = (service_name, ip, port)
        self._registered.pop(key, None)
        try:
            self._client.delete(
                f"{self.server}/nacos/v1/ns/instance",
                params=self._params({"serviceName": service_name,
                                     "ip": ip, "port": port,
                                     "groupName": group,
                                     "namespaceId": self.namespace}))
        except Exception as e:
            log.warning("nacos deregister %s failed: %s", service_name, e)

    # ------------------------------------------------------------------
    # 心跳（每 5s 一次，Nacos 默认实例超时 15s）
    # ------------------------------------------------------------------
    def _ensure_beat_thread(self) -> None:
        if self._beat_thread and self._beat_thread.is_alive():
            return
        self._beat_stop.clear()
        self._beat_thread = threading.Thread(
            target=self._beat_loop, name="nacos-heartbeat",
            daemon=True)
        self._beat_thread.start()

    def _beat_loop(self) -> None:
        while not self._beat_stop.is_set():
            for (service, ip, port), meta in list(self._registered.items()):
                beat = json.dumps({
                    "serviceName": service, "ip": ip, "port": port,
                    "cluster": "DEFAULT", "weight": 1.0,
                    "metadata": {"start": meta["start"]}})
                try:
                    self._client.put(
                        f"{self.server}/nacos/v1/ns/instance/beat",
                        params=self._params({
                            "serviceName": service, "ip": ip, "port": port,
                            "beat": beat}))
                except Exception:
                    pass
            self._beat_stop.wait(5)

    def close(self) -> None:
        self._beat_stop.set()
        for (service, ip, port) in list(self._registered):
            self.deregister_service(service, ip, port)
        try:
            self._client.close()
        except Exception:
            pass

    @staticmethod
    def local_ip() -> str:
        """容器/宿主机本机 IP（注册用）。"""
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.connect(("8.8.8.8", 80))
            ip = s.getsockname()[0]
            s.close()
            return ip
        except Exception:
            return "127.0.0.1"
