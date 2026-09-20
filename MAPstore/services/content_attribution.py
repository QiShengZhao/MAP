"""Signed, product-bound source capabilities for editorial commerce attribution."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
from typing import Any

CONTENT_ATTRIBUTION_PURPOSE = "journal_product"
CONTENT_ATTRIBUTION_VERSION = 1


def _encode(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode("ascii")


def _decode(value: str) -> bytes:
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


def issue_content_attribution_token(*, content_tenant_id: str, post_id: str,
                                    merchant_tenant_id: str, product_id: str,
                                    variant_id: str, secret: str) -> str:
    claims = {
        "v": CONTENT_ATTRIBUTION_VERSION,
        "purpose": CONTENT_ATTRIBUTION_PURPOSE,
        "source_id": f"journal:{content_tenant_id}:{post_id}",
        "content_tenant_id": content_tenant_id,
        "post_id": post_id,
        "merchant_tenant_id": merchant_tenant_id,
        "product_id": product_id,
        "variant_id": variant_id or "",
    }
    encoded = _encode(json.dumps(
        claims, sort_keys=True, separators=(",", ":")).encode("utf-8"))
    signature = hmac.new(
        secret.encode("utf-8"),
        b"shop-content-attribution-v1." + encoded.encode("ascii"),
        hashlib.sha256,
    ).digest()
    return f"{encoded}.{_encode(signature)}"


def verify_content_attribution_token(token: str, secret: str) -> dict[str, Any] | None:
    if not secret or not isinstance(token, str) or not token or len(token) > 2048:
        return None
    try:
        encoded, signature = token.split(".", 1)
        expected = hmac.new(
            secret.encode("utf-8"),
            b"shop-content-attribution-v1." + encoded.encode("ascii"),
            hashlib.sha256,
        ).digest()
        if not hmac.compare_digest(expected, _decode(signature)):
            return None
        claims = json.loads(_decode(encoded))
    except (ValueError, UnicodeError, json.JSONDecodeError):
        return None
    required = ("source_id", "content_tenant_id", "post_id",
                "merchant_tenant_id", "product_id", "variant_id")
    if (not isinstance(claims, dict)
            or claims.get("v") != CONTENT_ATTRIBUTION_VERSION
            or claims.get("purpose") != CONTENT_ATTRIBUTION_PURPOSE
            or any(not isinstance(claims.get(key), str) for key in required)
            or any(not claims.get(key) for key in required[:-1])):
        return None
    return claims
