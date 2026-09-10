"""Shared value-only contracts for product sale and delivery requirements.

No service imports another service's models. Regulatory review is an operator
approval of supplied evidence, never an assertion that a certificate is genuine.
"""
from __future__ import annotations

import hashlib
import json
import re
from datetime import date, datetime, timezone
from typing import Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class CustomField(BaseModel):
    model_config = ConfigDict(extra="forbid")
    key: str = Field(pattern=r"^[a-z][a-z0-9_]{0,39}$")
    label: str = Field(min_length=1, max_length=100)
    kind: Literal["text", "choice"] = "text"
    required: bool = True
    max_length: int = Field(default=200, ge=1, le=2000)
    choices: list[str] = Field(default_factory=list, max_length=50)

    @model_validator(mode="after")
    def valid_choices(self):
        if self.kind == "choice" and (not self.choices or any(not x.strip() for x in self.choices)):
            raise ValueError("choice field requires nonempty choices")
        if len(set(self.choices)) != len(self.choices):
            raise ValueError("duplicate customization choices")
        return self


class SalePolicy(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["physical", "digital", "subscription", "custom", "preorder"] = "physical"
    regulated_category: Literal["none", "food", "cosmetic", "supplement", "medical_device"] = "none"
    shipping_flags: list[Literal["battery", "liquid"]] = Field(default_factory=list, max_length=2)
    markets: list[str] = Field(default_factory=list, max_length=249)
    lot_tracking: bool = False
    minimum_shelf_life_days: int = Field(default=0, ge=0, le=3650)
    custom_fields: list[CustomField] = Field(default_factory=list, max_length=20)
    production_days: int = Field(default=0, ge=0, le=365)
    digital_key: str = Field(default="", max_length=512)
    digital_name: str = Field(default="", max_length=180)
    digital_sha256: str = Field(default="", max_length=64)
    interval: Literal["month", "year"] = "month"
    interval_count: int = Field(default=1, ge=1, le=12)
    sale_starts_at: datetime | None = None
    sale_ends_at: datetime | None = None
    dispatch_by: datetime | None = None
    preorder_capacity: int = Field(default=0, ge=0, le=1_000_000)

    @field_validator("markets")
    @classmethod
    def markets_valid(cls, values):
        normalized = [x.strip().upper() for x in values]
        if any(not re.fullmatch(r"[A-Z]{2}", x) for x in normalized):
            raise ValueError("markets require ISO alpha-2 country codes")
        if len(set(normalized)) != len(normalized):
            raise ValueError("duplicate markets")
        return normalized

    @field_validator("sale_starts_at", "sale_ends_at", "dispatch_by")
    @classmethod
    def dates_are_utc(cls, value):
        if value is None:
            return value
        if value.tzinfo is None:
            raise ValueError("sale dates require an explicit timezone")
        return value.astimezone(timezone.utc)

    @model_validator(mode="after")
    def coherent(self):
        if self.interval == "year" and self.interval_count > 3:
            raise ValueError("yearly billing interval cannot exceed three years")
        if len({x.key for x in self.custom_fields}) != len(self.custom_fields):
            raise ValueError("duplicate customization fields")
        if self.kind in {"digital", "subscription"} and (self.shipping_flags or self.lot_tracking or self.regulated_category != "none"):
            raise ValueError("nonphysical products cannot declare physical inventory requirements")
        if self.sale_starts_at and self.sale_ends_at and self.sale_starts_at >= self.sale_ends_at:
            raise ValueError("sale end must follow sale start")
        if self.dispatch_by and self.sale_ends_at and self.dispatch_by < self.sale_ends_at:
            raise ValueError("dispatch deadline cannot precede sale end")
        return self


def policy(value) -> SalePolicy:
    from pydantic import ValidationError
    try:
        return SalePolicy.model_validate({} if value is None else value)
    except (ValidationError, TypeError) as exc:
        raise HTTPException(422, "invalid sale policy: " + str(exc)) from exc


def review_digest(product: dict) -> str:
    material = {"sale_policy": policy(product.get("sale_policy")).model_dump(mode="json"),
                "certifications": product.get("certifications") or [],
                "name": product.get("name") or "", "description": product.get("description") or "",
                "names": product.get("names") or {}, "descriptions": product.get("descriptions") or {},
                "hs_code": product.get("hs_code"), "country_of_origin": product.get("country_of_origin")}
    return hashlib.sha256(json.dumps(material, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


def validate_sale_policy(product: dict, *, publishing: bool = False, country: str = "", now: datetime | None = None) -> SalePolicy:
    cfg = policy(product.get("sale_policy"))
    now = now or datetime.now(timezone.utc)
    if not publishing and not country:
        return cfg
    prior_review = product.get("sale_review") or {}
    if prior_review and (prior_review.get("status") != "approved" or prior_review.get("digest") != review_digest(product)):
        raise HTTPException(422, "product evidence requires current platform review")
    if product.get("battery") and "battery" not in cfg.shipping_flags:
        raise HTTPException(422, "battery product must declare its shipping requirements")
    if cfg.kind in {"digital", "subscription"}:
        prefix = f"deliverables/{product.get('tenant_id', '')}/"
        if (not product.get("tenant_id") or not cfg.digital_key.startswith(prefix)
                or ".." in cfg.digital_key or not cfg.digital_name
                or not re.fullmatch(r"[a-f0-9]{64}", cfg.digital_sha256)):
            raise HTTPException(422, "digital/subscription product requires its own uploaded delivery file")
    if cfg.kind == "subscription" and product.get("payment_provider") != "stripe":
        raise HTTPException(422, "subscriptions require Stripe Billing")
    if cfg.kind == "custom" and (not cfg.custom_fields or cfg.production_days <= 0):
        raise HTTPException(422, "custom product requires fields and production lead time")
    if cfg.kind == "preorder":
        if not all((cfg.sale_starts_at, cfg.sale_ends_at, cfg.dispatch_by, cfg.preorder_capacity)):
            raise HTTPException(422, "preorder requires a sale window, dispatch deadline and capacity")
        if cfg.dispatch_by <= now:
            raise HTTPException(422, "preorder dispatch deadline has passed")
    if cfg.regulated_category != "none" or cfg.shipping_flags:
        if not cfg.markets:
            raise HTTPException(422, "restricted goods require explicit destination markets")
        certificates = product.get("certifications") or []
        if not certificates:
            raise HTTPException(422, "restricted goods require supporting documents")
        approval = product.get("sale_review") or {}
        if approval.get("status") != "approved" or approval.get("digest") != review_digest(product):
            raise HTTPException(422, "product evidence requires current platform review")
        for cert in certificates:
            if not isinstance(cert, dict):
                raise HTTPException(422, "product document must be structured")
            if not cert.get("number") or not cert.get("type") or not cert.get("markets"):
                raise HTTPException(422, "document identity and markets are required")
            if (not str(cert.get("document_key") or "").startswith(f"certificates/{product.get('tenant_id')}/")
                    or ".." in str(cert.get("document_key"))
                    or not re.fullmatch(r"[a-f0-9]{64}", str(cert.get("document_sha256") or ""))):
                raise HTTPException(422, "supporting document upload required")
            expiry = str(cert.get("expires_at") or "")
            if expiry:
                try:
                    expiry_date = date.fromisoformat(expiry)
                except ValueError:
                    raise HTTPException(422, "document expiry must be YYYY-MM-DD") from None
                if expiry_date < now.date():
                    raise HTTPException(422, "product document has expired")
        covered = {str(m).upper() for cert in certificates for m in cert.get("markets", [])}
        if not set(cfg.markets).issubset(covered):
            raise HTTPException(422, "supporting documents do not cover all approved markets")
        if cfg.regulated_category in {"food", "cosmetic", "supplement"} and not cfg.lot_tracking:
            raise HTTPException(422, "this product category requires batch and expiry tracking")
    if country:
        if cfg.markets and country.upper() not in cfg.markets:
            raise HTTPException(422, "product is not approved for this destination")
        if cfg.kind == "preorder" and not (cfg.sale_starts_at <= now < cfg.sale_ends_at):
            raise HTTPException(409, "preorder sale window is closed")
    return cfg


def public_sale_policy(value) -> dict:
    cfg = policy(value)
    return cfg.model_dump(mode="json", exclude={"digital_key", "digital_sha256"})


def customization_snapshot(value: dict | None, cfg: SalePolicy) -> dict[str, str]:
    value = value or {}
    if not isinstance(value, dict) or any(not isinstance(v, str) for v in value.values()):
        raise HTTPException(422, "customization must contain text values")
    fields = {f.key: f for f in cfg.custom_fields}
    if set(value) - set(fields):
        raise HTTPException(422, "unknown customization field")
    out = {}
    for key, field in fields.items():
        text = value.get(key, "").strip()
        if field.required and not text:
            raise HTTPException(422, f"customization required: {field.label}")
        if len(text) > field.max_length or (text and field.kind == "choice" and text not in field.choices):
            raise HTTPException(422, f"invalid customization: {field.label}")
        out[key] = text
    return out
