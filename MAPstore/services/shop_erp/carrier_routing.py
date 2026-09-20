"""Fail-closed multi-carrier fulfillment selection.

Carrier master data is deliberately not a secret store.  It may describe a
destination allow-list and a carrier product/service code, while credentials
remain process-scoped environment variables.  A fulfillment rule therefore
stores an ordered primary + fallback list and this module chooses the first
channel that is both active and operational for the destination.

The selector does *not* create labels.  That boundary remains explicit until
the carrier account, sender record and customs declaration are configured; a
missing integration must never result in a fabricated tracking number.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Iterable, Mapping

from thor_platform.config import settings
from MAPstore.backend.platform_services.yunexpress_client import (
    yunexpress_setting,
)


_BOOKING_PROVIDERS = frozenset({"4px", "yunexpress"})
_IMPLEMENTED_BOOKING_PROVIDERS = frozenset({"yunexpress"})
_TRACKING_PROVIDERS = frozenset({"17track"})
_API_ALIASES = {"yuntu": "yunexpress"}


@dataclass(frozen=True)
class CarrierReadiness:
    """A secret-free, operator-safe readiness view for one carrier."""

    carrier_id: str
    code: str
    name: str
    api_type: str
    booking_mode: str
    active: bool
    destination_supported: bool
    auto_book: bool
    booking_ready: bool
    eligible: bool
    reason: str = ""

    def as_dict(self) -> dict:
        return {
            "id": self.carrier_id,
            "code": self.code,
            "name": self.name,
            "api_type": self.api_type,
            "booking_mode": self.booking_mode,
            "active": self.active,
            "destination_supported": self.destination_supported,
            "auto_book": self.auto_book,
            "booking_ready": self.booking_ready,
            "eligible": self.eligible,
            "reason": self.reason,
        }


@dataclass(frozen=True)
class CarrierSelection:
    """The result of evaluating a primary carrier and its ordered backups."""

    selected: object | None
    selected_readiness: CarrierReadiness | None
    attempts: tuple[CarrierReadiness, ...]
    fallback_used: bool

    def as_dict(self) -> dict:
        return {
            "selected_carrier_id": (
                self.selected_readiness.carrier_id
                if self.selected_readiness is not None else ""),
            "fallback_used": self.fallback_used,
            "attempts": [item.as_dict() for item in self.attempts],
        }


def destination_country(order: Mapping | None) -> str:
    """Read the normalized ISO-3166 alpha-2 country from an Order snapshot."""
    address = (order or {}).get("address") or {}
    if not isinstance(address, Mapping):
        return ""
    return str(address.get("country") or address.get("country_code")
               or address.get("countryCode") or "").strip().upper()


def _api_type(carrier) -> str:
    raw = str(getattr(carrier, "api_type", "") or "manual").strip().lower()
    return _API_ALIASES.get(raw, raw or "manual")


def _carrier_config(carrier) -> tuple[dict, str]:
    raw = getattr(carrier, "config", "")
    if raw in (None, ""):
        return {}, ""
    if isinstance(raw, Mapping):
        return dict(raw), ""
    try:
        value = json.loads(str(raw))
    except (TypeError, ValueError, json.JSONDecodeError):
        return {}, "invalid_config"
    if not isinstance(value, Mapping):
        return {}, "invalid_config"
    return dict(value), ""


def _countries(config: Mapping) -> tuple[frozenset[str] | None, str]:
    value = config.get("countries", config.get("country_codes", []))
    if value in (None, []):
        return None, ""
    if not isinstance(value, list):
        return None, "invalid_config"
    countries: set[str] = set()
    for item in value:
        country = str(item or "").strip().upper()
        if len(country) != 2 or not country.isalpha():
            return None, "invalid_config"
        countries.add(country)
    return frozenset(countries), ""


def _auto_book(config: Mapping) -> tuple[bool, str]:
    value = config.get("auto_book", False)
    if not isinstance(value, bool):
        return False, "invalid_config"
    return value, ""


def _service_code(config: Mapping) -> str:
    return str(config.get("service_code")
               or config.get("service_product_code") or "").strip()


def _credentials_configured(api_type: str) -> bool:
    if api_type == "4px":
        return bool(settings.FOURPX_APP_KEY.strip()
                    and settings.FOURPX_APP_SECRET.strip())
    if api_type == "yunexpress":
        return bool(yunexpress_setting(settings, "YUNEXPRESS_APP_ID").strip()
                    and yunexpress_setting(
                        settings, "YUNEXPRESS_APP_SECRET").strip()
                    and yunexpress_setting(
                        settings, "YUNEXPRESS_SOURCE_KEY").strip())
    return False


def carrier_readiness(carrier, country: str = "", *, shipping_flags: Iterable[str] = ()) -> CarrierReadiness:
    """Determine whether a carrier can be assigned without exposing secrets.

    ``auto_book`` makes API credentials and a configured service code required
    for eligibility.  Without it, a carrier remains selectable for a human
    workflow that supplies a carrier-issued tracking number.  This preserves
    existing manual fulfillment while preventing a half-configured API channel
    from winning an automatic route.
    """
    carrier_id = str(getattr(carrier, "id", "") or "")
    code = str(getattr(carrier, "code", "") or "")
    name = str(getattr(carrier, "name", "") or "")
    api_type = _api_type(carrier)
    active = bool(getattr(carrier, "is_active", False))
    config, error = _carrier_config(carrier)
    countries, countries_error = _countries(config)
    auto_book, auto_book_error = _auto_book(config)
    error = error or countries_error or auto_book_error
    accepted = config.get("accepted_goods", [])
    if not isinstance(accepted, list) or any(not isinstance(x, str) for x in accepted) or not set(shipping_flags).issubset(set(accepted)):
        error = "goods_not_supported"
    if shipping_flags and api_type == "yunexpress" and not goods_profile(config, shipping_flags):
        error = "goods_declaration_required"
    requested_country = str(country or "").strip().upper()
    destination_supported = not countries or (
        bool(requested_country) and requested_country in countries)

    if api_type in _BOOKING_PROVIDERS:
        booking_mode = "api"
    elif api_type in _TRACKING_PROVIDERS:
        booking_mode = "tracking_only"
    else:
        booking_mode = "manual"

    if not active:
        return CarrierReadiness(
            carrier_id, code, name, api_type, booking_mode, active,
            destination_supported, auto_book, False, False, "inactive")
    if error:
        return CarrierReadiness(
            carrier_id, code, name, api_type, booking_mode, active,
            destination_supported, auto_book, False, False, error)
    if not destination_supported:
        return CarrierReadiness(
            carrier_id, code, name, api_type, booking_mode, active,
            False, auto_book, False, False, "destination_not_supported")
    if not auto_book:
        return CarrierReadiness(
            carrier_id, code, name, api_type, booking_mode, active,
            True, False, False, True, "manual_tracking_required"
            if booking_mode == "tracking_only" else "")
    if booking_mode != "api":
        return CarrierReadiness(
            carrier_id, code, name, api_type, booking_mode, active,
            True, auto_book, False, False, "unsupported_auto_booking")
    if not _service_code(config):
        return CarrierReadiness(
            carrier_id, code, name, api_type, booking_mode, active,
            True, auto_book, False, False, "service_code_required")
    if not _credentials_configured(api_type):
        return CarrierReadiness(
            carrier_id, code, name, api_type, booking_mode, active,
            True, auto_book, False, False, "credentials_not_configured")
    if api_type not in _IMPLEMENTED_BOOKING_PROVIDERS:
        return CarrierReadiness(
            carrier_id, code, name, api_type, booking_mode, active,
            True, auto_book, False, False, "booking_client_unavailable")
    return CarrierReadiness(
        carrier_id, code, name, api_type, booking_mode, active,
        True, auto_book, True, True, "")


def select_carrier(carriers: Iterable, *, primary_id: str,
                   fallback_ids: Iterable[str] = (),
                   country: str = "", shipping_flags: Iterable[str] = ()) -> CarrierSelection:
    """Choose the first ready channel in a deterministic, deduplicated order."""
    by_id = {str(getattr(row, "id", "") or ""): row for row in carriers}
    ordered: list[str] = []
    for raw in (primary_id, *fallback_ids):
        carrier_id = str(raw or "").strip()
        if carrier_id and carrier_id not in ordered:
            ordered.append(carrier_id)
    attempts: list[CarrierReadiness] = []
    for index, carrier_id in enumerate(ordered):
        carrier = by_id.get(carrier_id)
        if carrier is None:
            readiness = CarrierReadiness(
                carrier_id, "", "", "", "manual", False, False,
                False, False, False, "carrier_not_found")
        else:
            readiness = carrier_readiness(carrier, country, shipping_flags=shipping_flags)
        attempts.append(readiness)
        if readiness.eligible:
            return CarrierSelection(
                carrier, readiness, tuple(attempts),
                fallback_used=index > 0)
    return CarrierSelection(None, None, tuple(attempts), False)


def order_shipping_flags(order):
    return {flag for item in (order or {}).get('items', []) for flag in (item.get('sale_snapshot') or {}).get('shipping_flags', [])}


def goods_profile(config, flags):
    profiles = config.get('goods_profiles') or {}
    if not isinstance(profiles, dict):
        return None
    value = profiles.get('+'.join(sorted(set(flags))))
    if not isinstance(value, dict) or not value.get('sensitive_type') or not value.get('dangerous_goods_type'):
        return None
    if any(not isinstance(v, (str, int)) or isinstance(v, bool) for v in value.values()):
        return None
    return {k: value[k] for k in ('sensitive_type', 'dangerous_goods_type')}
