"""Shared, fail-closed YunExpress OpenAPI client.

The provider's current OpenAPI contract uses an OAuth ``client_credentials``
token and signs every business request with::

    body=<exact-json>&date=<unix-milliseconds>&method=<METHOD>&uri=<URI>

The client deliberately has no logging and never puts credentials, access
tokens, request bodies, or provider response bodies into exception messages.
Only GET requests retry once on transient transport/502/503/504 failures.
Create/cancel requests never retry automatically. Callers should use the same
``customer_order_number`` when they explicitly retry a create operation.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import math
import os
import re
import time
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit

import httpx


TOKEN_PATH = "/openapi/oauth2/token"
COUNTRIES_PATH = "/v1/basic-data/countries/getlist"
PRODUCTS_PATH = "/v1/basic-data/products/getlist"
CREATE_ORDER_PATH = "/v1/order/package/create"
ORDER_INFO_PATH = "/v1/order/info/get"
LABEL_PATH = "/v1/order/label/get"
CANCEL_PATH = "/v1/order/cancel"
TRACK_PATH = "/v1/track-service/info/get"

ALLOWED_BASE_URLS = frozenset(
    {
        "https://openapi.yunexpress.cn",
        "https://openapi-sbx.yunexpress.cn",
    }
)

_COUNTRY_CODE_RE = re.compile(r"[A-Z]{2}")


def yunexpress_setting(config: Any, name: str, default: str = "") -> str:
    """Read deploy-time configuration even when an older Settings omits it.

    Pydantic ignores environment variables that are not declared on a settings
    model.  Reading the process environment first lets a rolling deployment
    safely inject YunExpress configuration before every service has the newer
    ``app.config`` schema.  Presence (including an explicitly empty value)
    takes precedence over the settings object.
    """
    env_value = os.getenv(name)
    if env_value is not None:
        return env_value
    return str(getattr(config, name, default) or "")


def normalize_country_code(value: Any, *, label: str = "country_code") -> str:
    """Return a canonical ISO 3166-1 alpha-2 destination code.

    Product availability is destination-specific.  Treating a malformed value
    as an unfiltered catalog request would let a caller select a service that
    is not eligible for the recipient country, so validation happens before
    any token or provider request is made.
    """
    if isinstance(value, bool):
        raise ValueError(f"YunExpress {label} must be ISO alpha-2")
    country_code = str(value or "").strip().upper()
    if not _COUNTRY_CODE_RE.fullmatch(country_code):
        raise ValueError(f"YunExpress {label} must be ISO alpha-2")
    return country_code


class YunExpressError(RuntimeError):
    """Safe provider/client error; ``detail`` never contains raw payloads."""

    def __init__(self, message: str, *, status_code: int | None = None,
                 provider_code: str = "") -> None:
        self.status_code = status_code
        self.provider_code = provider_code
        super().__init__(message)


class YunExpressConfigurationError(YunExpressError):
    """Raised before any network request when client configuration is unsafe."""


class YunExpressResponseError(YunExpressError):
    """Raised for a malformed or unsuccessful provider response."""


@dataclass(frozen=True)
class _Token:
    value: str
    expires_at: float


def _as_json_bytes(value: Any) -> bytes:
    """Encode JSON exactly once, without whitespace or ASCII escaping."""
    try:
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"),
                          allow_nan=False).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise ValueError("request payload must be finite JSON") from exc


def build_signature(*, app_secret: str, body: str, timestamp_ms: str,
                    method: str, uri: str) -> str:
    """Return YunExpress' Base64 HMAC-SHA256 request signature."""
    fields = []
    if body:
        fields.append(("body", body))
    fields.extend((("date", timestamp_ms), ("method", method.upper()),
                   ("uri", uri)))
    material = "&".join(f"{key}={value}" for key, value in fields)
    digest = hmac.new(app_secret.encode("utf-8"), material.encode("utf-8"),
                      hashlib.sha256).digest()
    return base64.b64encode(digest).decode("ascii")


def _safe_provider_message(value: Any) -> str:
    """Keep a short provider message while removing likely secrets/PII."""
    message = str(value or "").replace("\n", " ").replace("\r", " ")
    message = re.sub(
        r"(?i)(appsecret|secret|sourcekey|access[_-]?token|authorization|token)"
        r"\s*[:=]\s*[^,; ]+", r"\1=[REDACTED]", message)
    message = re.sub(r"(?i)bearer\s+[^,; ]+", "Bearer [REDACTED]", message)
    return message[:160]


def _first_value(root: Any, keys: tuple[str, ...]) -> Any:
    """Find a named value in nested provider envelopes, case-insensitively."""
    # New OpenAPI payloads use snake_case while older provider envelopes use
    # PascalCase (for example ``WayBillNumber``).  Treat separators as
    # presentation details so both versions are parsed without returning raw
    # envelopes to callers.
    normalise = lambda value: re.sub(r"[_-]", "", str(value).lower())
    wanted = {normalise(key) for key in keys}
    if isinstance(root, Mapping):
        for key, value in root.items():
            if normalise(key) in wanted and value not in (None, ""):
                return value
        for value in root.values():
            found = _first_value(value, keys)
            if found not in (None, ""):
                return found
    elif isinstance(root, list):
        for value in root:
            found = _first_value(value, keys)
            if found not in (None, ""):
                return found
    return None


def _copy_payload(payload: Any) -> Any:
    """Copy JSON-like provider data so a caller cannot mutate cached data."""
    try:
        return json.loads(json.dumps(payload, ensure_ascii=False))
    except (TypeError, ValueError):
        return None


class YunExpressClient:
    """Async YunExpress client with injectable ``httpx`` transport.

    ``transport`` is intended for deterministic tests (``httpx.MockTransport``)
    and does not weaken the hostname allow-list.  The client never follows
    redirects and passes the bounded timeout on every request.
    """

    def __init__(self, app_id: str, app_secret: str, source_key: str,
                 base_url: str = "https://openapi-sbx.yunexpress.cn",
                 timeout_seconds: float = 20.0,
                 token_safety_seconds: int = 60,
                 transport: httpx.AsyncBaseTransport | None = None,
                 client: httpx.AsyncClient | None = None,
                 asset_transport: httpx.AsyncBaseTransport | None = None,
                 clock: Any = time.monotonic,
                 wall_clock: Any = time.time) -> None:
        self.app_id = str(app_id or "").strip()
        self.app_secret = str(app_secret or "").strip()
        self.source_key = str(source_key or "").strip()
        if not self.app_id or not self.app_secret or not self.source_key:
            raise YunExpressConfigurationError(
                "YunExpress credentials are incomplete")

        self.base_url = self._validate_base_url(base_url)
        try:
            timeout = float(timeout_seconds)
        except (TypeError, ValueError) as exc:
            raise YunExpressConfigurationError("invalid YunExpress timeout") from exc
        if not 0.1 <= timeout <= 60.0:
            raise YunExpressConfigurationError(
                "YunExpress timeout must be between 0.1 and 60 seconds")
        self.timeout = httpx.Timeout(timeout, connect=min(timeout, 5.0))
        self.token_safety_seconds = max(0, min(int(token_safety_seconds), 600))
        self._clock = clock
        self._wall_clock = wall_clock
        self._token: _Token | None = None
        self._token_lock = asyncio.Lock()
        self._asset_transport = asset_transport
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(
            timeout=self.timeout, follow_redirects=False, trust_env=False,
            transport=transport)

    @staticmethod
    def _validate_base_url(value: str) -> str:
        raw = str(value or "").strip().rstrip("/")
        parts = urlsplit(raw)
        canonical = f"{parts.scheme.lower()}://{parts.hostname or ''}"
        if parts.port not in (None, 443):
            canonical += f":{parts.port}"
        if (canonical not in ALLOWED_BASE_URLS or parts.username or
                parts.password or parts.query or parts.fragment or
                parts.path not in ("", "/")):
            raise YunExpressConfigurationError(
                "YunExpress base URL is not an allowed HTTPS endpoint")
        return canonical

    @classmethod
    def from_settings(cls, config: Any = None) -> "YunExpressClient":
        """Build from process-scoped settings without exposing credentials."""
        if config is None:
            from MAPstore.core.config import settings as config
        return cls(
            app_id=yunexpress_setting(config, "YUNEXPRESS_APP_ID"),
            app_secret=yunexpress_setting(config, "YUNEXPRESS_APP_SECRET"),
            source_key=yunexpress_setting(config, "YUNEXPRESS_SOURCE_KEY"),
            base_url=yunexpress_setting(
                config, "YUNEXPRESS_API_BASE",
                "https://openapi-sbx.yunexpress.cn"),
        )

    async def close(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    async def __aenter__(self) -> "YunExpressClient":
        return self

    async def __aexit__(self, *_: Any) -> None:
        await self.close()

    def _uri(self, path: str, params: Mapping[str, Any] | None = None) -> str:
        raw = str(path or "")
        parsed = urlsplit(raw)
        if (not raw.startswith("/") or parsed.scheme or parsed.netloc or
                parsed.fragment or "\\" in raw or ".." in parsed.path):
            raise ValueError("YunExpress path must be a relative API path")
        query = list(parse_qsl(parsed.query, keep_blank_values=True))
        if params:
            query.extend((str(key), str(value)) for key, value in params.items()
                          if value is not None)
        # Stable query order makes the exact signed URI deterministic.
        encoded = urlencode(sorted(query), doseq=True)
        clean_path = parsed.path or "/"
        return f"{clean_path}?{encoded}" if encoded else clean_path

    async def _token_value(self) -> str:
        async with self._token_lock:
            now = float(self._clock())
            if self._token and now < self._token.expires_at:
                return self._token.value
            body = _as_json_bytes({
                "grantType": "client_credentials",
                "appId": self.app_id,
                "appSecret": self.app_secret,
                "sourceKey": self.source_key,
            })
            try:
                response = await self._client.post(
                    self.base_url + TOKEN_PATH, content=body,
                    headers={"content-type": "application/json",
                             "accept": "application/json"},
                    timeout=self.timeout)
            except httpx.HTTPError as exc:
                raise YunExpressError("YunExpress token request failed") from exc
            data = self._decode_response(response, TOKEN_PATH)
            token = _first_value(data, ("accessToken", "access_token", "token"))
            if not isinstance(token, str) or not token.strip():
                raise YunExpressResponseError(
                    "YunExpress token response did not contain an access token",
                    status_code=response.status_code)
            expires = _first_value(data, ("expiresIn", "expires_in"))
            try:
                lifetime = max(1, int(expires if expires is not None else 3600))
            except (TypeError, ValueError):
                lifetime = 3600
            self._token = _Token(token.strip(), now + max(
                1, lifetime - self.token_safety_seconds))
            return self._token.value

    async def get_access_token(self) -> str:
        """Return a cached token, refreshing it only when it is near expiry."""
        return await self._token_value()

    async def refresh_access_token(self) -> str:
        """Explicitly refresh the token (useful for an operator auth check)."""
        async with self._token_lock:
            self._token = None
        return await self._token_value()

    @staticmethod
    def _decode_response(response: httpx.Response, endpoint: str) -> Any:
        if response.status_code < 200 or response.status_code >= 300:
            # Preserve only the bounded machine code, never the response msg
            # (which may contain a recipient or customer order reference).
            provider_code = ""
            try:
                error = response.json()
                code = error.get("code") if isinstance(error, Mapping) else None
                if isinstance(code, str) and re.fullmatch(r"[A-Za-z0-9_]{1,32}", code):
                    provider_code = code
            except ValueError:
                pass
            raise YunExpressResponseError(
                f"YunExpress request failed (status={response.status_code}, "
                f"endpoint={endpoint})", status_code=response.status_code,
                provider_code=provider_code)
        try:
            return response.json()
        except (ValueError, json.JSONDecodeError) as exc:
            raise YunExpressResponseError(
                f"YunExpress returned invalid JSON (endpoint={endpoint})",
                status_code=response.status_code) from exc

    async def _request(self, method: str, path: str, *, params: Mapping[str, Any] | None = None,
                       payload: Any = None) -> Any:
        method = method.upper()
        uri = self._uri(path, params)
        body = "" if method == "GET" and payload is None else (
            _as_json_bytes(payload).decode("utf-8") if payload is not None else "")
        # Obtain the token before signing: OAuth/lock waits must not age date.
        # Only reads may retry. An ambiguous create/cancel must be reconciled
        # by its caller instead of duplicating a provider-side operation.
        attempts = 2 if method == "GET" else 1
        for attempt in range(attempts):
            token = await self._token_value()
            timestamp = str(int(float(self._wall_clock()) * 1000))
            signature = build_signature(app_secret=self.app_secret, body=body,
                                        timestamp_ms=timestamp, method=method,
                                        uri=uri)
            headers = {
                "content-type": "application/json;charset=utf-8",
                "accept": "application/json",
                "accept-language": "zh-CN",
                "sign": signature,
                "token": token,
                "date": timestamp,
            }
            try:
                response = await self._client.request(
                    method, self.base_url + uri,
                    content=body.encode("utf-8") if body else None,
                    headers=headers, timeout=self.timeout)
            except httpx.TransportError as exc:
                if attempt + 1 < attempts:
                    await asyncio.sleep(0.5)
                    continue
                raise YunExpressError(
                    f"YunExpress {method} request failed (endpoint={path})") from exc
            if response.status_code in {502, 503, 504} and attempt + 1 < attempts:
                await response.aclose()
                await asyncio.sleep(0.5)
                continue
            break
        data = self._decode_response(response, path)
        if isinstance(data, Mapping):
            success = data.get("success")
            code = _first_value(data, ("code", "errorCode", "error_code"))
            failed = success is False or (
                isinstance(success, str) and success.strip().lower() == "false")
            if not failed and code not in (None, 0, "0", "200", "0000", "success", "SUCCESS"):
                # Some provider endpoints omit ``success`` and use only code.
                failed = code not in ("", [])
            if failed:
                safe_code = _safe_provider_message(code)
                raise YunExpressResponseError(
                    "YunExpress business request failed"
                    + (f" (code={safe_code})" if safe_code else ""),
                    status_code=response.status_code, provider_code=safe_code)
        return data

    async def get_json(self, path: str, *, params: Mapping[str, Any] | None = None) -> Any:
        return await self._request("GET", path, params=params)

    async def post_json(self, path: str, payload: Any = None) -> Any:
        return await self._request("POST", path, payload={} if payload is None else payload)

    # Short aliases are useful for provider methods and preserve a small API.
    get = get_json
    post = post_json

    async def countries(self, *, params: Mapping[str, Any] | None = None) -> Any:
        return await self.get_json(COUNTRIES_PATH, params=params)

    get_countries = countries

    async def products(self, *, params: Mapping[str, Any] | None = None) -> Any:
        return await self.get_json(PRODUCTS_PATH, params=params)

    get_products = products

    async def products_for_country(self, country_code: str) -> Any:
        """Read provider services eligible for one destination country only.

        This intentionally has no unfiltered fallback.  A destination lookup
        must either use a valid ISO alpha-2 country code or fail before remote
        I/O, keeping downstream carrier selection fail-closed.
        """
        country = normalize_country_code(country_code)
        return await self.get_json(PRODUCTS_PATH,
                                   params={"country_code": country})

    get_products_for_country = products_for_country

    @staticmethod
    def _require_reference(value: str, label: str = "caller_reference") -> str:
        reference = str(value or "").strip()
        if not reference or len(reference) > 128:
            raise ValueError(f"{label} is required and must be at most 128 characters")
        return reference

    @staticmethod
    def _with_raw(result: dict[str, Any], payload: Any, include_raw: bool) -> dict[str, Any]:
        if include_raw:
            result["raw_payload"] = _copy_payload(payload)
        return result

    @staticmethod
    def _mapped_object(value: Any, fields: Mapping[str, tuple[str, ...]], *,
                       address_lines: bool = False) -> dict[str, Any]:
        """Map an input object to the provider's documented snake_case shape."""
        if not isinstance(value, Mapping):
            raise ValueError("YunExpress object payload has an invalid shape")
        result: dict[str, Any] = {}
        for target, aliases in fields.items():
            for alias in aliases:
                candidate = value.get(alias)
                if candidate not in (None, "", []):
                    if target == "address_lines" and isinstance(candidate, str):
                        candidate = [candidate]
                    result[target] = candidate
                    break
        if address_lines and "address_lines" in result:
            lines = result["address_lines"]
            if not isinstance(lines, list) or not all(isinstance(line, str) for line in lines):
                raise ValueError("YunExpress address_lines must be a string list")
        return result

    @classmethod
    def _mapped_address(cls, value: Any) -> dict[str, Any]:
        """Map the Order-owned address snapshot without losing ``line1``.

        Storefront orders persist ``line1``/``line2`` while YunExpress calls
        the field ``address_lines``.  Keeping this conversion at the provider
        boundary prevents a complete Order DTO from becoming an empty carrier
        address through an alias mismatch.
        """
        result = cls._mapped_object(value, {
            "first_name": ("first_name", "firstName", "name", "receiver_name"),
            "last_name": ("last_name", "lastName"),
            "company": ("company",),
            "country_code": ("country_code", "countryCode", "country"),
            "province": ("province", "state", "state_code"),
            "city": ("city",),
            "postal_code": ("postal_code", "postalCode", "zip", "postcode"),
            "phone_number": ("phone_number", "phone", "telephone"),
            "email": ("email",),
            "certificate_type": ("certificate_type",),
            "certificate_code": ("certificate_code",),
        })
        assert isinstance(value, Mapping)  # checked by ``_mapped_object``
        raw_lines = value.get("address_lines")
        if isinstance(raw_lines, str):
            raw_lines = [raw_lines]
        if raw_lines in (None, [], ""):
            raw_lines = [value.get("line1"), value.get("line2")]
        if all(line in (None, "") for line in raw_lines):
            raw_lines = [value.get("address") or value.get("street")]
        if not isinstance(raw_lines, (list, tuple)):
            raise ValueError("YunExpress receiver.address_lines must be a string list")
        lines = [str(line).strip() for line in raw_lines
                 if line not in (None, "") and str(line).strip()]
        if lines:
            result["address_lines"] = lines
        return result

    @staticmethod
    def _positive_number(value: Any, field: str) -> float:
        if isinstance(value, bool):
            raise ValueError(f"YunExpress {field} must be a positive number")
        try:
            number = float(value)
        except (TypeError, ValueError) as exc:
            raise ValueError(
                f"YunExpress {field} must be a positive number") from exc
        if not math.isfinite(number) or number <= 0:
            raise ValueError(f"YunExpress {field} must be a positive number")
        return number

    @classmethod
    def _validate_create_payload(cls, result: dict[str, Any]) -> None:
        """Fail before network I/O when booking facts are incomplete.

        Empty receiver/package/declaration structures are never useful to the
        carrier and can create orphaned or customs-invalid waybills.  All
        required facts must therefore come from Order/Catalog authorities.
        """
        if not str(result.get("product_code") or "").strip():
            raise ValueError("YunExpress product_code is required")
        receiver = result.get("receiver")
        if not isinstance(receiver, Mapping):
            raise ValueError("YunExpress receiver is required")
        for field in ("first_name", "country_code", "city", "address_lines"):
            if receiver.get(field) in (None, "", []):
                raise ValueError(f"YunExpress receiver.{field} is required")
        country = str(receiver.get("country_code") or "").strip().upper()
        if not re.fullmatch(r"[A-Z]{2}", country):
            raise ValueError("YunExpress receiver.country_code must be ISO alpha-2")
        receiver["country_code"] = country
        if not (str(receiver.get("phone_number") or "").strip()
                or str(receiver.get("email") or "").strip()):
            raise ValueError("YunExpress receiver phone_number or email is required")

        declarations = result.get("declaration_info")
        if not isinstance(declarations, list) or not declarations:
            raise ValueError("YunExpress declaration_info is required")
        for declaration in declarations:
            if not isinstance(declaration, dict):
                raise ValueError("YunExpress declaration_info has an invalid shape")
            if not str(declaration.get("name_en") or "").strip():
                raise ValueError("YunExpress declaration_info.name_en is required")
            quantity = declaration.get("quantity")
            if isinstance(quantity, bool):
                raise ValueError("YunExpress declaration_info.quantity must be positive")
            try:
                quantity_int = int(quantity)
            except (TypeError, ValueError) as exc:
                raise ValueError(
                    "YunExpress declaration_info.quantity must be positive") from exc
            if quantity_int <= 0 or quantity_int != quantity:
                raise ValueError("YunExpress declaration_info.quantity must be positive")
            declaration["quantity"] = quantity_int
            declaration["unit_price"] = cls._positive_number(
                declaration.get("unit_price"), "declaration_info.unit_price")
            declaration["unit_weight"] = cls._positive_number(
                declaration.get("unit_weight"), "declaration_info.unit_weight")
            currency = str(declaration.get("currency") or "").strip().upper()
            if not re.fullmatch(r"[A-Z]{3}", currency):
                raise ValueError(
                    "YunExpress declaration_info.currency must be ISO alpha-3")
            declaration["currency"] = currency

        packages = result.get("packages")
        if not isinstance(packages, list) or not packages:
            raise ValueError("YunExpress packages is required")
        for package in packages:
            if not isinstance(package, dict):
                raise ValueError("YunExpress packages has an invalid shape")
            package["weight"] = cls._positive_number(
                package.get("weight"), "packages.weight")

    @classmethod
    def _build_create_payload(cls, payload: Mapping[str, Any], reference: str) -> dict[str, Any]:
        """Build only documented ``package/create`` fields.

        Keeping this mapping explicit is important: ERP payloads commonly use
        ``items`` or an ``order`` wrapper, neither of which is part of the
        YunExpress wire contract.  Unknown fields are intentionally discarded.
        """
        order = payload.get("order")
        sources = [payload]
        if isinstance(order, Mapping):
            sources.append(order)

        def pick(*names: str) -> Any:
            for source in sources:
                for name in names:
                    value = source.get(name)
                    if value not in (None, "", []):
                        return value
            return None

        result: dict[str, Any] = {"customer_order_number": reference}
        scalar_aliases = {
            "product_code": ("product_code", "service_product_code", "service_code"),
            "platform_account_code": ("platform_account_code",),
            "source_code": ("source_code",),
            "sensitive_type": ("sensitive_type",),
            "label_type": ("label_type",),
            "point_relais_num": ("point_relais_num",),
            "weight_unit": ("weight_unit",),
            "size_unit": ("size_unit",),
            "dangerous_goods_type": ("dangerous_goods_type",),
        }
        for target, aliases in scalar_aliases.items():
            value = pick(*aliases)
            if value not in (None, "", []):
                result[target] = value

        receiver = pick("receiver", "recipient", "address")
        if receiver is not None:
            if isinstance(receiver, Mapping) and not receiver.get("email"):
                receiver = dict(receiver)
                receiver["email"] = pick("guest_email", "email")
            result["receiver"] = cls._mapped_address(receiver)
        sender = pick("sender")
        if sender is not None:
            result["sender"] = cls._mapped_object(sender, {
                "first_name": ("first_name", "firstName", "name"),
                "last_name": ("last_name", "lastName"),
                "company": ("company",),
                "country_code": ("country_code", "countryCode", "country"),
                "province": ("province", "state", "state_code"),
                "city": ("city",),
                "address_lines": ("address_lines", "address", "street"),
                "postal_code": ("postal_code", "postalCode", "zip", "postcode"),
                "phone_number": ("phone_number", "phone", "telephone"),
                "email": ("email",),
            }, address_lines=True)

        order_numbers = pick("order_numbers")
        if isinstance(order_numbers, Mapping):
            result["order_numbers"] = cls._mapped_object(order_numbers, {
                "waybill_number": ("waybill_number", "waybillNumber"),
                "platform_order_number": ("platform_order_number", "platformOrderNumber"),
                "tracking_number": ("tracking_number", "trackingNumber"),
                "reference_numbers": ("reference_numbers", "referenceNumbers"),
            })

        declarations = pick("declaration_info", "declarations", "items")
        if declarations is not None:
            if isinstance(declarations, Mapping):
                declarations = [declarations]
            if not isinstance(declarations, (list, tuple)):
                raise ValueError("YunExpress declaration_info must be a list")
            declaration_fields = {
                "sku_code": ("sku_code", "sku", "sku_id"),
                "name_en": ("name_en", "product_name_en", "name", "product_name", "title"),
                "name_local": ("name_local", "product_name_local", "name_cn"),
                "quantity": ("quantity", "qty"),
                "unit_price": ("unit_price", "price"),
                "unit_weight": ("unit_weight", "weight"),
                "hs_code": ("hs_code",), "sales_url": ("sales_url",),
                "currency": ("currency", "currency_code", "declare_currency"),
                "material": ("material",), "purpose": ("purpose",),
                "brand": ("brand",), "spec": ("spec",), "model": ("model",),
                "remark": ("remark",),
            }
            mapped_declarations = []
            order_currency = str(pick("currency") or "").strip().upper()
            for item in declarations:
                mapped = cls._mapped_object(item, declaration_fields)
                if isinstance(item, Mapping):
                    if "unit_price" not in mapped and item.get(
                            "unit_price_cents") not in (None, ""):
                        cents = cls._positive_number(
                            item.get("unit_price_cents"),
                            "declaration_info.unit_price_cents")
                        mapped["unit_price"] = cents / 100
                    if "unit_weight" not in mapped and item.get(
                            "unit_weight_g") not in (None, ""):
                        grams = cls._positive_number(
                            item.get("unit_weight_g"),
                            "declaration_info.unit_weight_g")
                        mapped["unit_weight"] = grams / 1000
                    if not mapped.get("currency") and order_currency:
                        mapped["currency"] = order_currency
                mapped_declarations.append(mapped)
            result["declaration_info"] = mapped_declarations

        packages = pick("packages", "package")
        if packages is None and result.get("declaration_info"):
            weight = sum(
                float(item.get("unit_weight") or 0)
                * int(item.get("quantity") or 0)
                for item in result["declaration_info"])
            packages = [{"weight": weight, "weight_unit": "KG"}]
        if isinstance(packages, Mapping):
            packages = [packages]
        if packages is not None:
            if not isinstance(packages, (list, tuple)):
                raise ValueError("YunExpress packages must be a list")
            package_fields = {
                "length": ("length",), "width": ("width",), "height": ("height",),
                "weight": ("weight",), "weight_unit": ("weight_unit",),
            }
            result["packages"] = [cls._mapped_object(item, package_fields)
                                   for item in packages]
        result.setdefault("weight_unit", "KG")

        customs = pick("customs_number")
        if isinstance(customs, Mapping):
            result["customs_number"] = cls._mapped_object(customs, {
                "tax_number": ("tax_number",), "ioss_code": ("ioss_code",),
                "vat_code": ("vat_code",), "eori_number": ("eori_number",),
            })
        extras = pick("extra_services")
        if extras is not None:
            if isinstance(extras, Mapping):
                extras = [extras]
            if not isinstance(extras, (list, tuple)):
                raise ValueError("YunExpress extra_services must be a list")
            result["extra_services"] = [cls._mapped_object(item, {
                "extra_code": ("extra_code",), "extra_value": ("extra_value",),
            }) for item in extras]
        cls._validate_create_payload(result)
        return result

    async def create_order(self, caller_reference: str = "",
                           payload: Mapping[str, Any] | None = None, *,
                           order_no: str | None = None,
                           include_raw: bool = False) -> dict[str, Any]:
        if order_no is not None:
            if caller_reference and str(caller_reference).strip() != str(order_no).strip():
                raise ValueError("caller_reference conflicts with order_no")
            caller_reference = order_no
        reference = self._require_reference(caller_reference)
        if payload is None:
            payload = {}
        if not isinstance(payload, Mapping):
            raise ValueError("create_order payload must be a JSON object")
        existing = payload.get("customer_order_number")
        if existing not in (None, "", reference):
            raise ValueError("payload customer_order_number conflicts with caller_reference")
        body = self._build_create_payload(payload, reference)
        response = await self.post_json(CREATE_ORDER_PATH, body)
        waybill = _first_value(response, (
            "waybill_number", "waybillNumber", "tracking_number", "trackingNumber",
            "tracking_no", "trackingNo"))
        if not isinstance(waybill, (str, int)) or not str(waybill).strip():
            raise YunExpressResponseError(
                "YunExpress create response did not contain a waybill number")
        waybill = str(waybill).strip()
        return self._with_raw({"caller_reference": reference,
                               "waybill_number": waybill,
                               "tracking_number": waybill}, response, include_raw)

    # Backwards-compatible provider terminology; creation remains strict.
    async def create_package(self, payload: Mapping[str, Any], *, caller_reference: str = "",
                             order_no: str | None = None,
                             include_raw: bool = False) -> dict[str, Any]:
        return await self.create_order(caller_reference, payload, order_no=order_no,
                                       include_raw=include_raw)

    async def order_info(self, caller_reference: str, *, include_raw: bool = False) -> dict[str, Any]:
        reference = self._require_reference(caller_reference)
        response = await self.get_json(ORDER_INFO_PATH,
                                       params={"order_number": reference})
        result = {"caller_reference": reference,
                  "waybill_number": _first_value(response, (
                      "waybill_number", "waybillNumber", "tracking_number", "trackingNumber"))}
        return self._with_raw(result, response, include_raw)

    get_order_info = order_info

    async def label(self, waybill_number: str, *, include_raw: bool = False) -> dict[str, Any]:
        waybill = self._require_reference(waybill_number, "waybill_number")
        response = await self.get_json(LABEL_PATH, params={"order_number": waybill})
        label_value = _first_value(response, (
            "label_string", "base64String", "base64_string", "label", "label_data"))
        if not label_value:
            label_url = _first_value(response, ("url", "label_url"))
            if label_url:
                label_value = await self._download_label(str(label_url))
        result = {"waybill_number": waybill, "label": label_value}
        return self._with_raw(result, response, include_raw)

    async def _download_label(self, url: str) -> str:
        """Read a bounded PDF only from documented/observed provider stores.

        No redirects, API credentials, arbitrary hosts, or raw URLs leave this
        boundary. Signed storage URLs must never be sent back to the browser.
        """
        try:
            parts = urlsplit(url)
            allowed = {
                "lbu-ctms-oss-uat.oss-cn-shenzhen.aliyuncs.com",
                "yunexpress-oss-pro.oss-cn-shenzhen.aliyuncs.com",
            }
            valid = (parts.scheme == "https" and parts.hostname in allowed
                     and parts.port in (None, 443) and not parts.username
                     and not parts.password and not parts.fragment)
        except ValueError:
            valid = False
        if not valid:
            raise YunExpressResponseError("YunExpress label storage URL is not allowed")
        try:
            # A separate client prevents injected API default headers/auth from
            # reaching object storage. Tests may inject an asset transport.
            async with httpx.AsyncClient(
                timeout=self.timeout, follow_redirects=False, trust_env=False,
                transport=self._asset_transport,
            ) as assets:
                async with assets.stream("GET", url) as response:
                    if response.status_code != 200:
                        raise YunExpressResponseError("YunExpress label download failed",
                                                      status_code=response.status_code)
                    content = bytearray()
                    async for chunk in response.aiter_bytes():
                        content.extend(chunk)
                        if len(content) > 4 * 1024 * 1024:
                            raise YunExpressResponseError("YunExpress label exceeds size limit")
        except httpx.HTTPError:
            raise YunExpressResponseError("YunExpress label download failed") from None
        if not content.startswith(b"%PDF-"):
            raise YunExpressResponseError("YunExpress label is not a PDF")
        return base64.b64encode(content).decode("ascii")

    get_label = label
    get_order_label = label

    async def cancel_order(self, caller_reference: str, *, reason: str = "",
                           include_raw: bool = False) -> dict[str, Any]:
        reference = self._require_reference(caller_reference)
        body: dict[str, Any] = {"customer_order_number": reference}
        if reason:
            body["reason"] = str(reason)[:256]
        response = await self.post_json(CANCEL_PATH, body)
        return self._with_raw({"caller_reference": reference, "cancelled": True},
                              response, include_raw)

    cancel = cancel_order

    async def track(self, tracking_number: str, *, include_raw: bool = False) -> dict[str, Any]:
        tracking = self._require_reference(tracking_number, "tracking_number")
        response = await self.get_json(TRACK_PATH, params={"order_number": tracking})
        events = _first_value(response, (
            "track_events", "events", "tracks", "tracking_events", "order_tracking_details"))
        if not isinstance(events, list) and isinstance(response, Mapping):
            data = response.get("data")
            if isinstance(data, list):
                events = data
        if not isinstance(events, list):
            events = []
        normalized = []
        for event in events:
            if not isinstance(event, Mapping):
                continue
            normalized.append({
                "status": _first_value(event, (
                    "track_node_code", "status", "status_code", "state")),
                "occurred_at": (_first_value(event, ("process_utc_time",))
                                or _first_value(event, (
                                    "occurred_at", "event_time", "time",
                                    "date", "process_date", "process_time"))),
                "location": _first_value(event, (
                    "location", "city", "site", "process_location", "process_city")),
                "description": _first_value(event, (
                    "description", "message", "remark", "content",
                    "process_content", "track_code_description")),
            })
        return self._with_raw({"tracking_number": tracking, "events": normalized},
                              response, include_raw)

    tracking = track
    get_tracking_info = track


__all__ = [
    "ALLOWED_BASE_URLS", "TOKEN_PATH", "COUNTRIES_PATH", "PRODUCTS_PATH",
    "CREATE_ORDER_PATH", "ORDER_INFO_PATH", "LABEL_PATH", "CANCEL_PATH",
    "TRACK_PATH", "YunExpressClient", "YunExpressError",
    "YunExpressConfigurationError", "YunExpressResponseError", "build_signature",
    "normalize_country_code", "yunexpress_setting",
]
