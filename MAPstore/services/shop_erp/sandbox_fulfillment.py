"""Explicit sandbox booking without exposing test orders to physical dispatch."""
from fastapi import HTTPException

from thor_platform.config import settings
from MAPstore.backend.platform_services.yunexpress_client import yunexpress_setting
from MAPstore.services.shop_erp.carrier_routing import _api_type
from MAPstore.services.shop_erp.yunexpress_integration import parse_carrier_config


def require_sandbox_booking(detail: dict, carrier) -> None:
    """Recheck provider environment before both batch creation and remote I/O."""
    if detail.get("is_test") is not True:
        raise HTTPException(409, "sandbox booking requires a test order")
    if (carrier is None or _api_type(carrier) != "yunexpress"
            or parse_carrier_config(carrier.config).get("sandbox_only") is not True):
        raise HTTPException(409, "sandbox booking requires an explicit sandbox carrier")
    base = yunexpress_setting(settings, "YUNEXPRESS_API_BASE").rstrip("/")
    if base != "https://openapi-sbx.yunexpress.cn":
        raise HTTPException(409, "sandbox booking requires the YunExpress sandbox environment")
