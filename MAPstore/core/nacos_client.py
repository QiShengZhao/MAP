"""Commerce-owned Nacos Open API v1 client.

Configuration fetches are strict: callers receive transport/status/JSON
errors and can fail startup rather than silently running with partial config.
Service registration remains best-effort at the registry helper boundary.
"""
from __future__ import annotations

import json
import logging
import math
import socket
import threading
import time
from typing import Any, Callable

import httpx

log = logging.getLogger("commerce.nacos")
DEFAULT_GROUP = "DEFAULT_GROUP"


class NacosClient:
    """Small synchronous Nacos client scoped to Commerce services."""

    def __init__(self, server: str = "http://nacos:8848",
                 namespace: str = "", username: str = "",
                 password: str = "", timeout: float = 3.0,
                 transport: httpx.BaseTransport | None = None,
                 heartbeat_interval: float = 5.0,
                 clock: Callable[[], float] = time.monotonic):
        self.server = (server or "").rstrip("/")
        if not self.server:
            raise ValueError("Commerce Nacos server URL is required")
        self.namespace = namespace or ""
        self._timeout = timeout
        self._heartbeat_interval = max(0.1, heartbeat_interval)
        self._clock = clock
        self._client = httpx.Client(timeout=timeout, transport=transport)
        self._token = ""
        self._token_refresh_at = 0.0
        self._credentials = (username, password) if username and password else None
        self._auth_lock = threading.Lock()
        self._beat_stop = threading.Event()
        self._beat_thread: threading.Thread | None = None
        self._registered: dict[tuple[str, str, int], dict[str, Any]] = {}
        self._lock = threading.RLock()
        if self._credentials:
            self._token = self._login(username, password)

    def _login(self, username: str, password: str) -> str:
        response = self._client.post(
            f"{self.server}/nacos/v1/auth/login",
            data={"username": username, "password": password},
        )
        response.raise_for_status()
        payload = response.json()
        token = payload.get("accessToken") if isinstance(payload, dict) else None
        if not token:
            raise RuntimeError("Commerce Nacos authentication returned no token")
        try:
            ttl = float(payload.get("tokenTtl", 18_000))
        except (TypeError, ValueError) as exc:
            raise RuntimeError("Commerce Nacos returned an invalid token TTL") from exc
        if not math.isfinite(ttl) or ttl <= 0:
            raise RuntimeError("Commerce Nacos returned an invalid token TTL")
        refresh_margin = min(60.0, max(0.1, ttl * 0.1))
        self._token = str(token)
        self._token_refresh_at = self._clock() + max(0.0, ttl - refresh_margin)
        return self._token

    def _params(self, extra: dict[str, Any] | None = None, *,
                namespace_key: str = "tenant") -> dict[str, Any]:
        params: dict[str, Any] = {namespace_key: self.namespace}
        if self._token:
            params["accessToken"] = self._token
        if extra:
            params.update(extra)
        return params

    def _refresh_token(self, *, force: bool = False,
                       rejected_token: str | None = None) -> str:
        if not self._credentials:
            return self._token
        with self._auth_lock:
            if force:
                # A concurrent request may already have renewed this token.
                if rejected_token and self._token != rejected_token:
                    return self._token
            elif self._clock() < self._token_refresh_at:
                return self._token
            return self._login(*self._credentials)

    @staticmethod
    def _replace_request_token(kwargs: dict[str, Any], token: str) -> None:
        for key in ("params", "data"):
            value = kwargs.get(key)
            if isinstance(value, dict) and "accessToken" in value:
                updated = dict(value)
                updated["accessToken"] = token
                kwargs[key] = updated

    @staticmethod
    def _request_token(kwargs: dict[str, Any]) -> str:
        for key in ("params", "data"):
            value = kwargs.get(key)
            if isinstance(value, dict) and value.get("accessToken"):
                return str(value["accessToken"])
        return ""

    def _request(self, method: str, url: str, **kwargs) -> httpx.Response:
        token = self._refresh_token()
        if token:
            self._replace_request_token(kwargs, token)
        response = self._client.request(method, url, **kwargs)
        if response.status_code in (401, 403) and self._credentials:
            rejected_token = self._request_token(kwargs)
            token = self._refresh_token(
                force=True, rejected_token=rejected_token)
            self._replace_request_token(kwargs, token)
            response = self._client.request(method, url, **kwargs)
        return response

    def get_config_json(self, data_id: str,
                        group: str = DEFAULT_GROUP) -> dict[str, Any] | None:
        """Fetch JSON config; return ``None`` when Nacos has no such entry."""
        response = self._request(
            "GET",
            f"{self.server}/nacos/v1/cs/configs",
            params=self._params({"dataId": data_id, "group": group}),
        )
        if response.status_code == 404 or not response.text:
            return None
        response.raise_for_status()
        value = response.json()
        return value if isinstance(value, dict) else None

    def register_service(self, service_name: str, ip: str, port: int,
                         metadata: dict[str, Any] | None = None,
                         group: str = DEFAULT_GROUP) -> bool:
        params: dict[str, Any] = self._params({
            "serviceName": service_name,
            "ip": ip,
            "port": port,
            "groupName": group,
            "healthy": "true",
            "enabled": "true",
            "weight": 1.0,
        }, namespace_key="namespaceId")
        if metadata:
            params["metadata"] = json.dumps(metadata, separators=(",", ":"))
        try:
            response = self._request(
                "POST",
                f"{self.server}/nacos/v1/ns/instance", data=params)
            if response.status_code not in (200, 201):
                log.warning("Commerce Nacos registration rejected for %s (%s)",
                            service_name, response.status_code)
                return False
        except httpx.HTTPError:
            log.warning("Commerce Nacos registration request failed for %s",
                        service_name)
            return False

        key = (service_name, ip, int(port))
        with self._lock:
            self._registered[key] = {"group": group, "start": time.time()}
        self._ensure_beat_thread()
        return True

    def _ensure_beat_thread(self) -> None:
        with self._lock:
            if self._beat_thread and self._beat_thread.is_alive():
                return
            self._beat_stop.clear()
            self._beat_thread = threading.Thread(
                target=self._beat_loop,
                name="commerce-nacos-heartbeat",
                daemon=True,
            )
            self._beat_thread.start()

    def _send_heartbeat(self, key: tuple[str, str, int]) -> None:
        with self._lock:
            metadata = self._registered.get(key)
        if not metadata:
            return
        service, ip, port = key
        beat = json.dumps({
            "serviceName": service,
            "ip": ip,
            "port": port,
            "cluster": "DEFAULT",
            "weight": 1.0,
            "metadata": {"start": metadata["start"]},
        }, separators=(",", ":"))
        try:
            self._request(
                "PUT",
                f"{self.server}/nacos/v1/ns/instance/beat",
                params=self._params({
                    "serviceName": service,
                    "ip": ip,
                    "port": port,
                    "groupName": metadata["group"],
                    "beat": beat,
                }, namespace_key="namespaceId"),
            ).raise_for_status()
        except Exception:  # noqa: BLE001 - don't terminate the heartbeat thread
            log.warning("Commerce Nacos heartbeat failed for %s", service)

    def _beat_loop(self) -> None:
        while not self._beat_stop.wait(self._heartbeat_interval):
            with self._lock:
                keys = list(self._registered)
            for key in keys:
                self._send_heartbeat(key)

    def deregister_service(self, service_name: str, ip: str, port: int,
                           group: str = DEFAULT_GROUP) -> None:
        key = (service_name, ip, int(port))
        with self._lock:
            self._registered.pop(key, None)
        try:
            response = self._request(
                "DELETE",
                f"{self.server}/nacos/v1/ns/instance",
                params=self._params({
                    "serviceName": service_name,
                    "ip": ip,
                    "port": port,
                    "groupName": group,
                }, namespace_key="namespaceId"),
            )
            response.raise_for_status()
        except httpx.HTTPError:
            log.warning("Commerce Nacos deregistration failed for %s",
                        service_name)

    def close(self) -> None:
        self._beat_stop.set()
        thread = self._beat_thread
        if thread and thread is not threading.current_thread():
            thread.join(timeout=min(self._heartbeat_interval + 0.5, 6.0))
        with self._lock:
            registered = [(key, value["group"])
                          for key, value in self._registered.items()]
        for (service_name, ip, port), group in registered:
            self.deregister_service(service_name, ip, port, group)
        self._client.close()

    @staticmethod
    def local_ip() -> str:
        """Resolve the container-facing address without sending application data."""
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.connect(("8.8.8.8", 80))
            return sock.getsockname()[0]
        except OSError:
            return "127.0.0.1"
        finally:
            sock.close()
