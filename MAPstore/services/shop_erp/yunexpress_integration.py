"""YunExpress ERP boundary.

The carrier client is intentionally kept outside this module.  This boundary
only defines the small operations ERP needs and normalizes their results.  A
client can be updated without making carrier credentials part of an API
response.  ``countries`` is read-only; ``create_order`` is the only operation
that may request a label and it always uses a stable caller reference.
"""
from __future__ import annotations

import base64
import binascii
import json
import logging
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from MAPstore.core.config import settings
from MAPstore.backend.platform_services.yunexpress_client import (
    YunExpressClient,
    YunExpressResponseError,
    normalize_country_code,
    yunexpress_setting,
)
from MAPstore.backend.platform_services.carriers import normalize_carrier_status

log = logging.getLogger("shop_erp.yunexpress")

@dataclass(frozen=True)
class YunExpressProbe:
    """Safe probe result suitable for returning to the ERP probe endpoint."""

    ok: bool
    configured: bool
    client_available: bool
    status: str

    def as_dict(self) -> dict[str, object]:
        return {
            "provider": "yunexpress",
            "ok": self.ok,
            "configured": self.configured,
            "client_available": self.client_available,
            "status": self.status,
            "read_only": True,
        }


def credentials_configured() -> bool:
    """Return only a boolean; never return or format credential values."""
    return bool(
        yunexpress_setting(settings, "YUNEXPRESS_APP_ID").strip()
        and yunexpress_setting(settings, "YUNEXPRESS_APP_SECRET").strip()
        and yunexpress_setting(settings, "YUNEXPRESS_SOURCE_KEY").strip()
    )


async def _maybe_await(value: Any) -> Any:
    if hasattr(value, "__await__"):
        return await value
    return value


async def _new_client() -> Any | None:
    """Build the one explicit client used by this integration boundary."""
    from_settings = getattr(YunExpressClient, "from_settings", None)
    if callable(from_settings):
        try:
            return await _maybe_await(from_settings(settings))
        except TypeError:
            return await _maybe_await(from_settings())
    return YunExpressClient(
        app_id=yunexpress_setting(settings, "YUNEXPRESS_APP_ID"),
        app_secret=yunexpress_setting(settings, "YUNEXPRESS_APP_SECRET"),
        source_key=yunexpress_setting(settings, "YUNEXPRESS_SOURCE_KEY"),
        base_url=yunexpress_setting(
            settings, "YUNEXPRESS_API_BASE",
            "https://openapi-sbx.yunexpress.cn"),
    )


async def _close_client(client: Any) -> None:
    for name in ("aclose", "close"):
        method = getattr(client, name, None)
        if callable(method):
            try:
                await _maybe_await(method())
            except Exception:  # noqa: BLE001 - cleanup must not mask result
                log.debug("yunexpress client cleanup failed", exc_info=True)
            return


def _status_from_probe(value: Any) -> tuple[bool, str]:
    if isinstance(value, Mapping):
        nested = value.get("data")
        if isinstance(nested, Mapping):
            value = nested
        ok = bool(value.get("ok", value.get("ready", False)))
        if "ok" not in value and "ready" not in value:
            ok = str(value.get("status", "")).strip().lower() in {
                "ok", "ready", "healthy", "success",
            } or value.get("success") is True or value.get("status_code") == 200
    else:
        ok = bool(value)
    return ok, "ready" if ok else "remote_unavailable"


def _probe_country(value: Any) -> str:
    """Extract one ISO-2 destination from the provider country response."""
    candidates: list[Any] = []
    if isinstance(value, Mapping):
        for key in ("data", "detail", "result", "countries", "list"):
            nested = value.get(key)
            if nested is not None:
                candidates.append(nested)
    else:
        candidates.append(value)
    while candidates:
        current = candidates.pop(0)
        if isinstance(current, Mapping):
            for key in ("country_code", "countryCode", "code", "iso2", "iso_code", "name"):
                raw = str(current.get(key) or "").strip().upper()
                if re.fullmatch(r"[A-Z]{2}", raw):
                    return raw
            for nested in current.values():
                if isinstance(nested, (Mapping, list, tuple)):
                    candidates.append(nested)
        elif isinstance(current, (list, tuple)):
            candidates.extend(current)
        else:
            raw = str(current or "").strip().upper()
            if re.fullmatch(r"[A-Z]{2}", raw):
                return raw
    return ""


async def probe_yunexpress() -> YunExpressProbe:
    """Run the client's read-only probe and return a secret-free verdict."""
    configured = credentials_configured()
    if not configured:
        return YunExpressProbe(False, False, False, "credentials_not_configured")
    try:
        client = await _new_client()
    except Exception:  # noqa: BLE001 - details stay in logs only
        log.warning("yunexpress client initialization failed", exc_info=True)
        return YunExpressProbe(False, True, False, "client_initialization_failed")
    if client is None:
        return YunExpressProbe(False, True, False, "client_unavailable")
    try:
        # Countries is a provider-owned read-only endpoint and also exercises
        # OAuth/signing without creating a package or consuming inventory.
        result = await _maybe_await(client.countries())
        countries_ok, _ = _status_from_probe(result)
        if not countries_ok:
            return YunExpressProbe(False, True, True, "countries_unavailable")
        # A country dictionary alone does not prove that booking can work.
        # Booking always needs a destination-scoped service product, so probe
        # the same allow-list endpoint used by the real fulfillment path.
        country = _probe_country(result) or "US"
        products_for_country = getattr(client, "products_for_country", None)
        if not callable(products_for_country):
            return YunExpressProbe(False, True, True,
                                   "catalog_endpoint_unavailable")
        products = _product_rows(
            await _maybe_await(products_for_country(country)))
        if not products:
            return YunExpressProbe(False, True, True, "catalog_empty")
        return YunExpressProbe(True, True, True, "ready")
    except Exception:  # noqa: BLE001 - provider details are not API data
        log.warning("yunexpress read-only probe failed", exc_info=True)
        # This includes provider 404/403 responses.  Do not report healthy
        # when the destination product catalog required for booking is down.
        return YunExpressProbe(False, True, True, "catalog_unavailable")
    finally:
        await _close_client(client)


def _tracking_from_result(value: Any) -> str:
    """Extract a provider-issued tracking number; reject every empty result."""
    if isinstance(value, Mapping):
        for key in ("tracking_no", "tracking_number", "trackingNo",
                    "trackingNumber", "waybill_no", "waybill_number",
                    "waybillNumber"):
            candidate = str(value.get(key) or "").strip()
            if candidate:
                return candidate
        for key in ("data", "result", "waybill", "shipment"):
            nested = value.get(key)
            if nested is not None:
                found = _tracking_from_result(nested)
                if found:
                    return found
    return ""


async def create_yunexpress_waybill(*, order: Mapping[str, Any],
                                    items: list[Mapping[str, Any]],
                                    service_code: str,
                                    idempotency_key: str,
                                    customer_order_number: str = "") -> str:
    """Ask YunExpress for one waybill and return only its real tracking no.

    ``customer_order_number`` is stable across retries and is the provider's
    idempotency key.  A missing provider-issued number is a hard failure, so
    callers cannot mark an order shipped with an internal id or placeholder.
    """
    if not service_code.strip():
        raise ValueError("service_code is required")
    if not idempotency_key.strip():
        raise ValueError("idempotency_key is required")
    client = await _new_client()
    if client is None:
        raise RuntimeError("yunexpress client unavailable")
    try:
        # Keep the authoritative Order snapshot attached to the payload.  The
        # shared carrier client maps its currency, guest email, address.line1
        # and cent-denominated item amounts to the YunExpress wire contract
        # and rejects missing booking facts before making a network request.
        payload = {
            "service_product_code": service_code,
            "order": dict(order),
            "receiver": dict(order.get("address") or {}),
            "items": [dict(item) for item in items],
        }
        reference = (customer_order_number or str(order.get("order_no")
                                                   or order.get("id") or "").strip())
        result = await _maybe_await(client.create_order(reference, payload))
        tracking = _tracking_from_result(result)
        if not tracking:
            raise RuntimeError("yunexpress response did not include tracking")
        return tracking
    finally:
        await _close_client(client)


async def recover_yunexpress_waybill(customer_order_number: str) -> str:
    """Query an existing provider order before retrying a create request."""
    reference = str(customer_order_number or "").strip()
    if not reference:
        raise ValueError("customer_order_number is required")
    client = await _new_client()
    if client is None:
        raise RuntimeError("yunexpress client unavailable")
    try:
        try:
            result = await _maybe_await(client.order_info(reference))
        except YunExpressResponseError as exc:
            # Official 02039006 is the only confirmed not-found response.
            # Authentication, outages and ambiguous failures must stop creates.
            if exc.status_code in {200, 400, 404} and exc.provider_code == "02039006":
                return ""
            raise
        return _tracking_from_result(result)
    finally:
        await _close_client(client)


async def cancel_yunexpress_waybill(customer_order_number: str, *,
                                    reason: str = "") -> None:
    """Cancel a provider order by its stable customer order number.

    Success is intentionally represented only by returning.  Provider errors
    remain failures so the durable fulfillment intent can stay recoverable
    instead of being deleted while remote state is uncertain.
    """
    reference = str(customer_order_number or "").strip()
    if not reference:
        raise ValueError("customer_order_number is required")
    client = await _new_client()
    if client is None:
        raise RuntimeError("yunexpress client unavailable")
    try:
        result = await _maybe_await(client.cancel_order(reference,
                                                        reason=reason))
        if not isinstance(result, Mapping) or result.get("cancelled") is not True:
            raise RuntimeError("yunexpress cancellation was not confirmed")
    finally:
        await _close_client(client)


def _safe_label_url(value: Any) -> str | None:
    """Expose only a bounded PDF data URL; never pass provider URLs through."""
    raw = str(value or "").strip()
    if raw.startswith("data:application/pdf;base64,"):
        encoded = raw.partition(",")[2]
    else:
        encoded = raw
    if not encoded or len(encoded) > 8 * 1024 * 1024:
        return None
    if not re.fullmatch(r"[A-Za-z0-9+/=]+", encoded):
        return None
    try:
        decoded = base64.b64decode(encoded, validate=True)
    except (ValueError, binascii.Error):
        return None
    if not decoded or len(decoded) > 4 * 1024 * 1024:
        return None
    return "data:application/pdf;base64," + encoded


async def yunexpress_shipment_status(tracking_number: str) -> dict[str, Any]:
    """Fetch label and normalized tracking data without exposing raw payloads."""
    tracking = str(tracking_number or "").strip()
    if not tracking:
        return {"booking_status": "pending", "label_url": None,
                "label_ready": False, "tracking_status": "",
                "tracking_events": []}
    client = await _new_client()
    if client is None:
        raise RuntimeError("yunexpress client unavailable")
    try:
        label_result = await _maybe_await(client.get_label(tracking))
        track_result = await _maybe_await(client.track(tracking))
        label = label_result.get("label") if isinstance(label_result, Mapping) else None
        events_raw = track_result.get("events", []) if isinstance(track_result, Mapping) else []
        events: list[dict[str, str]] = []
        for event in events_raw if isinstance(events_raw, list) else []:
            if not isinstance(event, Mapping):
                continue
            events.append({
                "status": normalize_carrier_status(event.get("status"))[:64],
                "occurred_at": str(event.get("occurred_at") or "")[:64],
                "location": str(event.get("location") or event.get("city") or "")[:128],
                "description": str(event.get("description") or event.get("message") or "")[:256],
            })
        current = events[-1].get("status", "") if events else ""
        return {
            "booking_status": "succeeded",
            "label_url": _safe_label_url(label),
            "label_ready": bool(_safe_label_url(label)),
            "tracking_status": current,
            "tracking_events": events,
        }
    finally:
        await _close_client(client)


def _product_rows(value: Any) -> list[dict[str, object]]:
    """Keep only provider product metadata safe for ERP configuration."""
    if isinstance(value, Mapping):
        for key in ("products", "items", "data", "detail", "result", "list"):
            if key in value:
                return _product_rows(value[key])
        return []
    if not isinstance(value, (list, tuple)):
        return []
    result = []
    for row in value:
        if not isinstance(row, Mapping):
            continue
        code = str(row.get("service_code") or row.get("service_product_code")
                   or row.get("code") or row.get("product_code") or "").strip()
        name = str(row.get("name") or row.get("product_name") or "").strip()
        if code:
            result.append({"code": code, "name": name})
    return result


async def list_yunexpress_products() -> list[dict[str, object]]:
    """Read the provider product catalog without returning raw responses."""
    if not credentials_configured():
        raise RuntimeError("yunexpress credentials not configured")
    client = await _new_client()
    if client is None:
        raise RuntimeError("yunexpress client unavailable")
    try:
        rows = _product_rows(await _maybe_await(client.products()))
        return rows
    finally:
        await _close_client(client)


async def list_yunexpress_products_for_country(
        country_code: str) -> list[dict[str, object]]:
    """Return only safe provider product DTOs for one destination country.

    The country is normalized and validated before constructing a client.  An
    invalid destination therefore cannot degrade into a global product lookup
    or trigger any provider I/O.  Provider responses are reduced to the same
    code/name DTO used by the catalog endpoint; credentials, rates and raw
    response data never cross this boundary.
    """
    country = normalize_country_code(country_code)
    if not credentials_configured():
        raise RuntimeError("yunexpress credentials not configured")
    client = await _new_client()
    if client is None:
        raise RuntimeError("yunexpress client unavailable")
    try:
        products_for_country = getattr(client, "products_for_country", None)
        if not callable(products_for_country):
            # A rolling deployment must not silently fall back to a global
            # catalog if its shared client is older than this contract.
            raise RuntimeError("yunexpress destination product lookup unavailable")
        rows = _product_rows(await _maybe_await(products_for_country(country)))
        return rows
    finally:
        await _close_client(client)


def parse_carrier_config(raw: Any) -> dict[str, Any]:
    if isinstance(raw, Mapping):
        return dict(raw)
    if not raw:
        return {}
    try:
        value = json.loads(str(raw))
    except (TypeError, ValueError, json.JSONDecodeError):
        return {}
    return dict(value) if isinstance(value, Mapping) else {}
