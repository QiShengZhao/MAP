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
    from thor_platform.config import settings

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
    from thor_platform.config import settings

    monkeypatch.setattr(settings, "YUNEXPRESS_APP_ID", "app-id")
    monkeypatch.setattr(settings, "YUNEXPRESS_APP_SECRET", "app-secret")
    monkeypatch.setattr(settings, "YUNEXPRESS_SOURCE_KEY", "source-key")
    carrier = _carrier("yun", api_type="yuntu",
                       config='{"auto_book":true,"countries":["US"]}')

    readiness = carrier_readiness(carrier, "US")
    assert readiness.api_type == "yunexpress"
    assert readiness.eligible is False
    assert readiness.reason == "service_code_required"


def test_4px_is_never_auto_ready_without_implemented_booking_client(
        monkeypatch):
    from thor_platform.config import settings

    monkeypatch.setattr(settings, "FOURPX_APP_KEY", "configured-key")
    monkeypatch.setattr(settings, "FOURPX_APP_SECRET", "configured-secret")
    carrier = _carrier(
        "4px", api_type="4px",
        config='{"auto_book":true,"countries":["US"],"service_code":"4PX"}')

    readiness = carrier_readiness(carrier, "US")
    assert readiness.booking_mode == "api"
    assert readiness.booking_ready is False
    assert readiness.eligible is False
    assert readiness.reason == "booking_client_unavailable"


def test_sensitive_goods_require_explicit_carrier_scope():
    ordinary=_carrier('ordinary',config='{"countries":["US"]}')
    battery=_carrier('battery',config='{"countries":["US"],"accepted_goods":["battery"]}')
    assert not carrier_readiness(ordinary,'US',shipping_flags={'battery'}).eligible
    assert carrier_readiness(battery,'US',shipping_flags={'battery'}).eligible
    assert not carrier_readiness(battery,'US',shipping_flags={'battery','liquid'}).eligible
    assert not carrier_readiness(battery,'CA',shipping_flags={'battery'}).eligible
    from MAPstore.services.shop_erp.carrier_routing import goods_profile
    assert not goods_profile({}, {'battery'})
    assert goods_profile({'goods_profiles':{'battery':{'sensitive_type':'test-sensitive','dangerous_goods_type':'test-danger'}}},{'battery'}) == {'sensitive_type':'test-sensitive','dangerous_goods_type':'test-danger'}
