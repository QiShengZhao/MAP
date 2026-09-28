"""承运商适配器边界与通用轨迹状态处理。"""
from dataclasses import dataclass, field
from typing import Protocol, runtime_checkable


@dataclass
class TrackInfo:
    """承运商返回的标准轨迹结果。"""

    status: str = ""
    events: list[dict[str, str]] = field(default_factory=list)


@dataclass(frozen=True)
class RegistrationResult:
    """承运商注册的标准结果；兼容无查询号但已幂等成功的响应。"""

    registered: bool = False
    tracking_number: str | None = None


class YunExpressTrackingAdapter:
    """Real YunExpress tracking adapter used by the Order-owned poller.

    YunExpress does not require a separate tracking subscription step for the
    provider-issued waybill, so ``register`` only records the same real number
    as registered.  Each provider query is isolated to one waybill: a failure
    for one buyer shipment cannot suppress updates for the rest of a batch.
    """

    BATCH_LIMIT = 1

    @property
    def enabled(self) -> bool:
        from MAPstore.core.config import settings
        from MAPstore.backend.platform_services.yunexpress_client import (
            yunexpress_setting,
        )

        return bool(yunexpress_setting(settings, "YUNEXPRESS_APP_ID").strip()
                    and yunexpress_setting(
                        settings, "YUNEXPRESS_APP_SECRET").strip()
                    and yunexpress_setting(
                        settings, "YUNEXPRESS_SOURCE_KEY").strip())

    async def register(self, tracking_no: str) -> RegistrationResult:
        number = str(tracking_no or "").strip()
        if not number:
            return RegistrationResult()
        return RegistrationResult(registered=True, tracking_number=number)

    async def get_track_info(self, numbers: list[str]) -> dict[str, TrackInfo]:
        if not self.enabled:
            return {}
        from MAPstore.core.config import settings
        from MAPstore.backend.platform_services.yunexpress_client import (
            YunExpressClient,
        )

        client = YunExpressClient.from_settings(settings)
        try:
            result: dict[str, TrackInfo] = {}
            for raw in numbers:
                number = str(raw or "").strip()
                if not number:
                    continue
                payload = await client.track(number)
                events = list(payload.get("events") or [])
                status = next((str(event.get("status") or "")
                               for event in reversed(events)
                               if isinstance(event, dict)
                               and event.get("status")), "")
                result[number] = TrackInfo(status=status, events=[
                    {
                        "status": str(event.get("status") or ""),
                        "occurred_at": str(event.get("occurred_at") or ""),
                        "location": str(event.get("location") or ""),
                        "description": str(event.get("description") or ""),
                    }
                    for event in events if isinstance(event, dict)
                ])
            return result
        finally:
            await client.close()


@runtime_checkable
class CarrierAdapter(Protocol):
    """承运商适配器的最小异步接口，不包含数据库操作。"""

    BATCH_LIMIT: int = 40

    @property
    def enabled(self) -> bool:
        ...

    async def register(self, tracking_no: str) -> RegistrationResult:
        ...

    async def get_track_info(self, numbers: list[str]) -> dict[str, TrackInfo]:
        ...


_STATUS_ALIASES = {
    # 17TRACK 官方状态：注册/揽收前置阶段
    "info_received": "shipped",
    "inforeceived": "shipped",
    "pending": "shipped",
    "picked_up": "in_transit",
    "pickedup": "in_transit",
    "in_transit": "in_transit",
    "intransit": "in_transit",
    "transit": "in_transit",
    "in_transit_status": "in_transit",
    # 17TRACK 官方状态：待取件/派送尝试
    "available_for_pickup": "out_for_delivery",
    "availableforpickup": "out_for_delivery",
    "attempt_fail": "out_for_delivery",
    "attemptfail": "out_for_delivery",
    "out_for_delivery": "out_for_delivery",
    "outfordelivery": "out_for_delivery",
    "delivered": "delivered",
    "delivery": "delivered",
    "completed": "delivered",
    "signed": "delivered",
    "exception": "exception",
    "abnormal": "exception",
    "delivery_failed": "exception",
    "deliveryfailed": "exception",
    "failed": "exception",
    "undelivered": "exception",
    "alert": "exception",
    "expired": "exception",
    "not_found": "exception",
    "notfound": "exception",
    "delivery_failure": "exception",
    "deliveryfailure": "exception",
    "returned": "returned",
    "return_to_sender": "returned",
    "returntosender": "returned",
}


def normalize_carrier_status(status: object) -> str:
    """将承运商状态转换为稳定的 snake_case 值。"""
    if status is None:
        return ""
    value = str(status).strip().lower()
    if not value:
        return ""
    normalized = value.replace("-", "_").replace(" ", "_")
    return _STATUS_ALIASES.get(normalized, normalized)


def get_carrier_adapter(carrier: str | None) -> CarrierAdapter | None:
    """返回已支持承运商的适配器；未知承运商保持手工物流模式。"""
    raw = str(carrier or "").strip().lower()
    if raw.startswith("17track:"):
        provider_code = raw.removeprefix("17track:").strip()
        if provider_code.isdigit() and int(provider_code) > 0:
            from MAPstore.backend.platform_services.tracking17 import Track17Adapter

            return Track17Adapter(carrier_code=int(provider_code))
    key = (raw
           .replace("_", "").replace("-", "").replace(" ", ""))
    if key in {"17track", "track17"}:
        from MAPstore.backend.platform_services.tracking17 import Track17Adapter

        return Track17Adapter()
    if key in {"yunexpress", "yuntu"}:
        return YunExpressTrackingAdapter()
    return None
