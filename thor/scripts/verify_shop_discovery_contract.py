"""Read-only discovery release gate. Never sends credentials or business writes."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import ipaddress
import json
import math
from pathlib import Path
import re
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

MAX_RESPONSE_BYTES = 2 * 1024 * 1024


class ContractError(ValueError):
    pass


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def normalize_base(value: str) -> str:
    parsed = urlsplit(value)
    if (parsed.scheme not in {"http", "https"} or not parsed.hostname
            or parsed.username is not None or parsed.password is not None
            or parsed.query or parsed.fragment or parsed.path not in {"", "/"}):
        raise ContractError("base_url_must_be_an_http_origin_without_credentials")
    try:
        parsed.port
    except ValueError as exc:
        raise ContractError("invalid_base_url_port") from exc
    return value.rstrip("/")


def _object(payload: object) -> dict:
    if not isinstance(payload, dict):
        raise ContractError("response_must_be_an_object")
    for name in ("mock", "is_mock", "fallback"):
        if name in payload and payload[name] is not False:
            raise ContractError("mock_or_fallback_response")
    if str(payload.get("source", "")).lower() in {"mock", "demo", "fallback"}:
        raise ContractError("mock_or_fallback_response")
    return payload


def validate_theme(payload: object) -> dict:
    data = _object(payload)
    if "theme" not in data or (data["theme"] is not None and not isinstance(data["theme"], dict)):
        raise ContractError("missing_or_invalid_theme")
    if "site" in data and data["site"] is not None and not isinstance(data["site"], dict):
        raise ContractError("invalid_site")
    return {"configured": data.get("site") is not None}


def validate_marketplace(payload: object) -> dict:
    data = _object(payload)
    products = data.get("products")
    if not isinstance(products, list) or not products:
        raise ContractError("marketplace_has_no_products")
    identities: set[tuple[str, str]] = set()
    for product in products:
        row = _object(product)
        seller = row.get("seller")
        if not isinstance(seller, dict) or any(
                not isinstance(seller.get(key), str) or not seller[key].strip()
                for key in ("tenant_id", "store_slug")):
            raise ContractError("missing_seller_identity")
        product_id = row.get("id")
        if not isinstance(product_id, str) or not product_id.strip():
            raise ContractError("missing_product_identity")
        identity = (seller["tenant_id"], product_id)
        if identity in identities:
            raise ContractError("duplicate_seller_product")
        identities.add(identity)
        price = row.get("price_cents")
        if isinstance(price, bool) or not isinstance(price, int) or price < 0:
            raise ContractError("invalid_minor_unit_price")
        if not isinstance(row.get("currency"), str) or not re.fullmatch(r"[A-Z]{3}", row["currency"]):
            raise ContractError("invalid_currency")
    return {"product_count": len(products), "seller_count": len({item[0] for item in identities})}


def _get(base: str, path: str, timeout: float) -> tuple[int, bytes, str]:
    host = urlsplit(base).hostname
    try:
        loopback = ipaddress.ip_address(host).is_loopback
    except ValueError:
        loopback = host == "localhost"
    # Local acceptance must not leak through an ambient corporate HTTP proxy.
    handlers = [NoRedirect()]
    if loopback:
        handlers.append(ProxyHandler({}))
    opener = build_opener(*handlers)
    request = Request(base + path, headers={"Accept": "application/json", "User-Agent": "MAP-Discovery-Release-Gate/1"}, method="GET")
    try:
        response = opener.open(request, timeout=timeout)
    except HTTPError as exc:
        response = exc
    with response:
        body = response.read(MAX_RESPONSE_BYTES + 1)
        if len(body) > MAX_RESPONSE_BYTES:
            raise ContractError("response_too_large")
        return response.status, body, response.headers.get_content_type()


def run_checks(base_url: str, timeout: float = 10) -> dict:
    base = normalize_base(base_url)
    if not math.isfinite(timeout) or not 0 < timeout <= 60:
        raise ContractError("timeout_must_be_between_zero_and_60")
    checks = []
    endpoints = (
        ("theme", "/v1/shop/storefront/theme", validate_theme),
        ("marketplace", "/v1/shop/marketplace/products?page=1&page_size=12", validate_marketplace),
        ("invalid_preview_denied", "/v1/shop/storefront/previews/release-gate-invalid-token/frame", None),
    )
    for name, path, validator in endpoints:
        result = {"name": name, "path": path, "ok": False}
        try:
            status, body, content_type = _get(base, path, timeout)
            result["http_status"] = status
            if validator is None:
                if status not in {401, 403, 404, 410}:
                    raise ContractError("invalid_preview_token_not_denied")
            else:
                if status != 200:
                    raise ContractError("unexpected_http_status")
                if content_type != "application/json" and not content_type.endswith("+json"):
                    raise ContractError("response_is_not_json")
                try:
                    payload = json.loads(body)
                except (ValueError, UnicodeError) as exc:
                    raise ContractError("malformed_json") from exc
                result["facts"] = validator(payload)
            result.update(ok=True, response_sha256=hashlib.sha256(body).hexdigest())
        except ContractError as exc:
            result["error"] = str(exc)
        except (URLError, OSError, TimeoutError):
            result["error"] = "transport_error"
        checks.append(result)
    return {
        "schema_version": 1,
        "scope": "read_only_discovery_contract_not_production_certification",
        "base_url": base,
        "checked_at": datetime.now(timezone.utc).isoformat(),
        "ok": all(check["ok"] for check in checks),
        "checks": checks,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", required=True, help="Explicit HTTP(S) origin, with no authentication or path")
    parser.add_argument("--timeout", type=float, default=10)
    parser.add_argument("--output", type=Path, help="Optional evidence JSON; contains no response bodies")
    args = parser.parse_args()
    try:
        report = run_checks(args.base_url, args.timeout)
    except ContractError as exc:
        report = {"schema_version": 1, "ok": False, "error": str(exc)}
    encoded = json.dumps(report, ensure_ascii=True, indent=2) + "\n"
    if args.output:
        args.output.write_text(encoded, encoding="utf-8")
    print(encoded, end="")
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
