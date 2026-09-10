"""Catalog-owned product compliance validation.

The Catalog service is the only authority allowed to persist product copy and
certification metadata.  Keeping this guard at that owner boundary means both
platform and ERP create/update calls receive the same fail-closed decision.
"""
from __future__ import annotations

from collections.abc import Mapping
from datetime import date
import re

from fastapi import HTTPException


# Certification marks remain Latin abbreviations in every supported locale.
# Boundaries deliberately exclude ordinary words such as ICE and PIECE.
CERT_CLAIM_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("UN38.3", re.compile(r"(?<![A-Z0-9])UN\s*38[.\-\s]?3(?![A-Z0-9])", re.I)),
    ("FCC", re.compile(r"(?<![A-Z0-9])FCC(?![A-Z0-9])", re.I)),
    ("CE", re.compile(r"(?<![A-Z0-9])CE(?![A-Z0-9])")),
    ("ROHS", re.compile(r"(?<![A-Z0-9])ROHS(?![A-Z0-9])", re.I)),
    ("EN71", re.compile(r"(?<![A-Z0-9])EN\s*71(?![A-Z0-9])", re.I)),
    ("UKCA", re.compile(r"(?<![A-Z0-9])UKCA(?![A-Z0-9])", re.I)),
    ("PSE", re.compile(r"(?<![A-Z0-9])PSE(?![A-Z0-9])")),
    ("CCC", re.compile(r"(?<![A-Z0-9])CCC(?![A-Z0-9])")),
    ("REACH", re.compile(r"(?<![A-Z0-9])REACH(?![A-Z0-9])", re.I)),
)

# Backwards-compatible name used by the historical catalog audit script.
_CERT_CLAIM_RULES = CERT_CLAIM_RULES


def normalize_cert_type(raw: object) -> str:
    """Canonicalize certificate types used by claims and battery checks."""
    value = str(raw or "").strip().upper().replace(" ", "").replace("_", "")
    if re.fullmatch(r"UN38[.\-]?3", value):
        return "UN38.3"
    return value.replace("-", "")


# Backwards-compatible alias for the previous platform-layer helper.
_norm_cert_type = normalize_cert_type


def held_cert_types(certifications: object) -> set[str]:
    if not isinstance(certifications, list):
        return set()
    return {
        normalize_cert_type(cert.get("type"))
        for cert in certifications
        if isinstance(cert, dict) and cert.get("type")
    }


def _all_copy(product: Mapping[str, object]) -> str:
    values = [str(product.get("name") or ""),
              str(product.get("description") or "")]
    for field in ("names", "descriptions"):
        localized = product.get(field)
        if isinstance(localized, Mapping):
            values.extend(str(value or "") for value in localized.values())
    return "\n".join(values)


def _validate_structured_certifications(certifications: object) -> list[dict]:
    if not isinstance(certifications, list):
        raise HTTPException(400, "certifications must be a list")
    checked: list[dict] = []
    today = date.today()
    for cert in certifications:
        if (not isinstance(cert, dict)
                or not str(cert.get("type") or "").strip()
                or not str(cert.get("number") or "").strip()
                or not isinstance(cert.get("markets"), list)
                or not cert["markets"]
                or any(not str(market or "").strip()
                       for market in cert["markets"])):
            raise HTTPException(
                400, "each certification requires type, number and markets")
        expires_raw = str(cert.get("expires_at") or "").strip()
        if expires_raw:
            try:
                expires = date.fromisoformat(expires_raw[:10])
            except ValueError as exc:
                raise HTTPException(
                    400, f"certification {cert['type']} has invalid expires_at") from exc
            if expires < today:
                raise HTTPException(
                    400, f"certification {cert['type']} expired at {expires.isoformat()}")
        checked.append(cert)
    return checked


def validate_product_compliance(product: Mapping[str, object]) -> None:
    """Reject an unsafe active listing before Catalog persists it.

    Drafts may retain pending copy while operations collect evidence.  The
    complete merged product must be checked again whenever it is activated.
    """
    if not bool(product.get("active", True)):
        return

    certifications = product.get("certifications") or []
    claims = [claim for claim, pattern in CERT_CLAIM_RULES
              if pattern.search(_all_copy(product))]
    compliance_required = bool(product.get("compliance_required", False))

    # Any certificate recorded on an active listing must be actionable
    # evidence rather than a type label alone.  An empty list remains valid for
    # ordinary products that make no regulated claim.
    _validate_structured_certifications(certifications)

    held = held_cert_types(certifications)
    missing = [claim for claim in claims if claim not in held]
    if missing:
        raise HTTPException(
            400, "product text claims uncertified marks: "
                 + ", ".join(missing)
                 + "; add the matching certifications or remove the claim")

    if not compliance_required:
        return
    if bool(product.get("battery", False)) and "UN38.3" not in held:
        raise HTTPException(400, "battery product requires UN38.3 certification")
    if not certifications:
        raise HTTPException(
            400, "active compliant product requires certifications")


def validate_product_listing(product: Mapping[str, object]) -> None:
    """Reject an incomplete active listing at the Catalog owner boundary.

    Drafts deliberately remain editable while merchandising data is being
    prepared. Every path that can persist or activate a product calls this
    guard with the complete final state, so platform, ERP and import callers
    cannot disagree about what is sellable.
    """
    try:
        price_cents = int(product.get("price_cents") or 0)
    except (TypeError, ValueError) as exc:
        raise HTTPException(422, "上架商品售价必须是大于 0 的整数") from exc
    if price_cents < 0:
        raise HTTPException(422, "商品售价不能小于 0")
    if not bool(product.get("active", True)):
        return
    if not str(product.get("name") or "").strip():
        raise HTTPException(422, "product name is required before listing")
    category_id = str(product.get("category_id") or "").strip()
    if price_cents <= 0 or not category_id:
        raise HTTPException(422, "上架商品必须填写售价（大于 0）并选择分类")
