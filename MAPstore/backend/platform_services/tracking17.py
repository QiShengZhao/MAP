"""17TRACK 跨境物流轨迹客户端与官方运输商目录。

免费额度 100 单/月实时查询；未配置 TRACK17_API_KEY 时所有方法降级为 no-op
（enabled=False），调用方据此跳过注册/轮询，仅保留手工运单号展示。
"""
import logging
import time
from typing import Protocol, runtime_checkable

import httpx

from MAPstore.core.config import settings
from MAPstore.backend.platform_services.carriers import (
    CarrierAdapter, RegistrationResult, TrackInfo, normalize_carrier_status)

log = logging.getLogger(__name__)
TRACK17_CARRIER_CATALOG_URL = (
    "https://res.17track.net/asset/carrier/info/apicarrier.all.json")
_CATALOG_TTL_SECONDS = 60 * 60
_catalog_cache: tuple[float, list[dict]] | None = None


@runtime_checkable
class Track17ClientProtocol(Protocol):
    """17TRACK 客户端的最小可替换接口。"""

    enabled: bool

    async def register(self, tracking_no: str,
                       carrier_code: int | None = None) -> str | None:
        ...

    async def get_track_info(self, numbers: list[str],
                             carrier_code: int | None = None) -> dict:
        ...


class Track17Error(Exception):
    def __init__(self, code: int, message: str):
        self.code = code
        super().__init__(f"17track api error {code}: {message}")


class Track17Client:
    BATCH_LIMIT = 40  # 17TRACK 批量接口单次上限

    def __init__(self, api_key: str = "", base_url: str = ""):
        self.api_key = api_key or settings.TRACK17_API_KEY
        self.base_url = (base_url or settings.TRACK17_API_BASE).rstrip("/")

    @property
    def enabled(self) -> bool:
        return bool(self.api_key)

    async def _post(self, path: str, body: list) -> dict:
        async with httpx.AsyncClient(timeout=15) as cli:
            r = await cli.post(f"{self.base_url}{path}", json=body,
                               headers={"17token": self.api_key,
                                        "Content-Type": "application/json"})
            r.raise_for_status()
            d = r.json()
        if d.get("code", 0) != 0:
            raise Track17Error(d.get("code", -1), str(d.get("message", "")))
        return d.get("data") or {}

    async def register(self, tracking_no: str,
                       carrier_code: int | None = None) -> str | None:
        """注册运单，返回 17track_num；已注册/无效运单返回 None。"""
        return (await self.register_with_result(
            tracking_no, carrier_code=carrier_code)).tracking_number

    async def register_with_result(
            self, tracking_no: str,
            carrier_code: int | None = None) -> RegistrationResult:
        """返回结构化注册结果，保留 register 的旧字符串 API。"""
        if not self.enabled:
            return RegistrationResult()
        item: dict[str, object] = {"number": tracking_no}
        if carrier_code is not None:
            item["carrier"] = carrier_code
        try:
            data = await self._post("/register", [item])
        except Track17Error as e:
            # v2.2/v2.4 对“已注册”的错误码不同，均视为成功前置。
            if e.code in {-18019901, -18019904}:
                return RegistrationResult(registered=True)
            log.warning("track17 register failed %s: %s", tracking_no, e)
            return RegistrationResult()
        except Exception:
            log.exception("track17 register transport error %s", tracking_no)
            return RegistrationResult()
        accepted = data.get("accepted") or []
        number = (accepted[0] or {}).get("track17_num") if accepted else None
        return RegistrationResult(registered=bool(accepted),
                                  tracking_number=number)

    async def get_track_info(self, numbers: list[str],
                             carrier_code: int | None = None) -> dict:
        """批量查询轨迹。返回 {运单号: {"status": str, "events": [
        {"occurred_at": iso, "location": str, "description": str}]}，
        仅包含查询成功的运单。"""
        if not self.enabled or not numbers:
            return {}
        result: dict = {}
        body = []
        for number in numbers[:self.BATCH_LIMIT]:
            item: dict[str, object] = {"number": number}
            if carrier_code is not None:
                item["carrier"] = carrier_code
            body.append(item)
        try:
            data = await self._post("/gettrackinfo", body)
        except Exception:
            log.exception("track17 gettrackinfo failed")
            return {}
        for item in data.get("accepted") or []:
            num = item.get("number", "")
            info = item.get("track_info") or {}
            status = ((info.get("latest_status") or {}).get("status") or "").lower()
            events = []
            for prov in ((info.get("tracking") or {}).get("providers") or []):
                for ev in prov.get("events") or []:
                    events.append({
                        "occurred_at": ev.get("time_iso") or ev.get("time_utc") or "",
                        "location": ev.get("location") or "",
                        "description": ev.get("description") or "",
                    })
            # 多承运商段合并时按时间排序（旧到新），交由入库层去重
            events.sort(key=lambda e: e["occurred_at"])
            result[num] = {"status": status, "events": events}
        return result


class Track17Adapter:
    """将 17TRACK 客户端接入统一承运商适配器边界。"""

    BATCH_LIMIT = CarrierAdapter.BATCH_LIMIT

    def __init__(self, client: Track17ClientProtocol | None = None,
                 carrier_code: int | None = None):
        self.client = client or Track17Client()
        self.carrier_code = carrier_code

    @property
    def enabled(self) -> bool:
        return self.client.enabled

    async def register(self, tracking_no: str) -> RegistrationResult:
        register_with_result = getattr(self.client, "register_with_result", None)
        if register_with_result is not None:
            if self.carrier_code is None:
                return await register_with_result(tracking_no)
            return await register_with_result(
                tracking_no, carrier_code=self.carrier_code)
        if self.carrier_code is None:
            result = await self.client.register(tracking_no)
        else:
            result = await self.client.register(
                tracking_no, carrier_code=self.carrier_code)
        return RegistrationResult(registered=bool(result),
                                  tracking_number=result)

    async def get_track_info(self, numbers: list[str]) -> dict[str, TrackInfo]:
        if self.carrier_code is None:
            result = await self.client.get_track_info(numbers)
        else:
            result = await self.client.get_track_info(
                numbers, carrier_code=self.carrier_code)
        return {
            number: TrackInfo(
                status=normalize_carrier_status(info.get("status")),
                events=list(info.get("events") or []),
            )
            for number, info in result.items()
        }


def parse_track17_carrier_catalog(payload: object) -> list[dict]:
    """Validate and normalize the public 17TRACK carrier-code document."""
    if not isinstance(payload, list):
        raise ValueError("17TRACK carrier catalog must be a list")
    carriers: list[dict] = []
    seen: set[int] = set()
    for raw in payload:
        if not isinstance(raw, dict):
            continue
        try:
            provider_code = int(raw.get("key"))
        except (TypeError, ValueError):
            continue
        if provider_code <= 0 or provider_code in seen:
            continue
        name_en = str(raw.get("_name") or "").strip()
        name_zh = str(raw.get("_name_zh-cn") or "").strip()
        name = name_zh or name_en
        if not name:
            continue
        seen.add(provider_code)
        carriers.append({
            "provider_code": provider_code,
            "name": name[:128],
            "name_en": (name_en or name)[:128],
            "country_iso": str(raw.get("_country_iso") or "").strip().upper()[:2],
            "homepage": str(raw.get("_url") or "").strip()[:500],
        })
    if not carriers:
        raise ValueError("17TRACK carrier catalog is empty")
    return carriers


async def fetch_track17_carrier_catalog(*, force: bool = False) -> list[dict]:
    """Fetch the documented public carrier-code list with a one-hour cache."""
    global _catalog_cache
    now = time.monotonic()
    if (not force and _catalog_cache is not None
            and now - _catalog_cache[0] < _CATALOG_TTL_SECONDS):
        return _catalog_cache[1]
    async with httpx.AsyncClient(timeout=20, follow_redirects=True) as cli:
        response = await cli.get(TRACK17_CARRIER_CATALOG_URL)
        response.raise_for_status()
        carriers = parse_track17_carrier_catalog(response.json())
    _catalog_cache = (now, carriers)
    return carriers
