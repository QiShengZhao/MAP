"""Multi-channel carrier routing must remain deterministic and fail closed."""
from types import SimpleNamespace

from MAPstore.services.shop_erp.carrier_routing import (
    carrier_readiness, select_carrier)


def _carrier(carrier_id: str, *, api_type: str = "manual",
             config: str = "", active: bool = True):
    return SimpleNamespace(
        id=carrier_id, code=carrier_id.upper(), name=carrier_id,
        api_type=api_type, config=config, is_active=active)


def test_destination_mismatch_uses_ordered_manual_fallback():
    primary = _carrier("primary", config='{"countries":["CA"]}')
    fallback = _carrier("fallback", config='{"countries":["US"]}')

    selection = select_carrier(
        [primary, fallback], primary_id="primary",
        fallback_ids=["fallback"], country="US")

    assert selection.selected is fallback
    assert selection.fallback_used is True
    assert [item.reason for item in selection.attempts] == [
        "destination_not_supported", ""]


def test_auto_booking_never_uses_half_configured_api_channel(monkeypatch):
    from app.config import settings

    monkeypatch.setattr(settings, "FOURPX_APP_KEY", "")
    monkeypatch.setattr(settings, "FOURPX_APP_SECRET", "")
    primary = _carrier(
        "4px", api_type="4px",
        config='{"countries":["US"],"auto_book":true,"service_code":"TEST"}')
    fallback = _carrier("manual")

    readiness = carrier_readiness(primary, "US")
    assert readiness.eligible is False
    assert readiness.reason == "credentials_not_configured"
    selection = select_carrier(
        [primary, fallback], primary_id="4px", fallback_ids=["manual"],
        country="US")
    assert selection.selected is fallback
    assert selection.fallback_used is True


def test_auto_booking_requires_service_code_even_with_credentials(monkeypatch):
    from app.config import settings

    monkeypatch.setattr(settings, "YUNEXPRESS_CUSTOMER_CODE", "customer")
    monkeypatch.setattr(settings, "YUNEXPRESS_API_KEY", "api-key")
    carrier = _carrier("yun", api_type="yuntu",
                       config='{"auto_book":true,"countries":["US"]}')

    readiness = carrier_readiness(carrier, "US")
    assert readiness.api_type == "yunexpress"
    assert readiness.eligible is False
    assert readiness.reason == "service_code_required"
