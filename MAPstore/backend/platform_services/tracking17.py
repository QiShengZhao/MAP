"""17TRACK 跨境物流轨迹客户端（v2.2 REST API）。

免费额度 100 单/月实时查询；未配置 TRACK17_API_KEY 时所有方法降级为 no-op
（enabled=False），调用方据此跳过注册/轮询，仅保留手工运单号展示。
"""
import logging
from typing import Protocol, runtime_checkable

import httpx

from app.config import settings
from MAPstore.backend.platform_services.carriers import (
    CarrierAdapter, RegistrationResult, TrackInfo, normalize_carrier_status)

log = logging.getLogger(__name__)


@runtime_checkable
class Track17ClientProtocol(Protocol):
    """17TRACK 客户端的最小可替换接口。"""

    enabled: bool

    async def register(self, tracking_no: str) -> str | None:
        ...

    async def get_track_info(self, numbers: list[str]) -> dict:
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

    async def register(self, tracking_no: str) -> str | None:
        """注册运单，返回 17track_num；已注册/无效运单返回 None。"""
        return (await self.register_with_result(tracking_no)).tracking_number

    async def register_with_result(self, tracking_no: str) -> RegistrationResult:
        """返回结构化注册结果，保留 register 的旧字符串 API。"""
        if not self.enabled:
            return RegistrationResult()
        try:
            data = await self._post("/register", [{"number": tracking_no}])
        except Track17Error as e:
            # -18019904=已注册（视为成功前置）；其余记录日志人工核对
            if e.code == -18019904:
                return RegistrationResult(registered=True)
            log.warning("track17 register failed %s: %s", tracking_no, e)
            return RegistrationResult()
        except Exception:
            log.exception("track17 register transport error %s", tracking_no)
            return RegistrationResult()
        accepted = (data.get("accepted") or [{}])
        number = (accepted[0] or {}).get("track17_num") if accepted else None
        return RegistrationResult(registered=bool(number),
                                 tracking_number=number)

    async def get_track_info(self, numbers: list[str]) -> dict:
        """批量查询轨迹。返回 {运单号: {"status": str, "events": [
        {"occurred_at": iso, "location": str, "description": str}]}，
        仅包含查询成功的运单。"""
        if not self.enabled or not numbers:
            return {}
        result: dict = {}
        try:
            data = await self._post(
                "/gettrackinfo", [{"number": n} for n in numbers[:self.BATCH_LIMIT]])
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

    def __init__(self, client: Track17ClientProtocol | None = None):
        self.client = client or Track17Client()

    @property
    def enabled(self) -> bool:
        return self.client.enabled

    async def register(self, tracking_no: str) -> RegistrationResult:
        register_with_result = getattr(self.client, "register_with_result", None)
        if register_with_result is not None:
            return await register_with_result(tracking_no)
        result = await self.client.register(tracking_no)
        return RegistrationResult(registered=bool(result),
                                  tracking_number=result)

    async def get_track_info(self, numbers: list[str]) -> dict[str, TrackInfo]:
        result = await self.client.get_track_info(numbers)
        return {
            number: TrackInfo(
                status=normalize_carrier_status(info.get("status")),
                events=list(info.get("events") or []),
            )
            for number, info in result.items()
        }
