"""Merchant-facing CRUD and preview API for deterministic fulfillment rules."""
from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, field_validator, model_validator
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from MAPstore.backend.domain.erp_models import (
    ErpCarrier, ErpFulfillmentRule, ErpWarehouse,
)
from MAPstore.runtime.auth import AuthContext, get_auth, require_role
from app.infra.db import get_db_for
from app.infra.db_bindings import ERP
from MAPstore.services.shop_erp.audit import record_audit
from MAPstore.services.shop_erp.fulfillment_rules import (
    active_fulfillment_rules, first_matching_rule, normalize_conditions,
)
from MAPstore.services.shop_erp.order_client import erp_order_client


router = APIRouter(prefix="/v1/erp/fulfillment/rules",
                   tags=["shop-erp-fulfillment-rules"])
get_db = get_db_for(ERP)
_operator = require_role("owner", "admin", "operator", "manager")


class FulfillmentRuleIn(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    priority: int = Field(default=100, ge=0, le=1_000_000)
    enabled: bool = True
    conditions: dict = Field(default_factory=dict)
    carrier_id: str = Field(default="", max_length=36)
    warehouse_id: str = Field(default="", max_length=36)

    @field_validator("conditions")
    @classmethod
    def _conditions(cls, value):
        return normalize_conditions(value)

    @model_validator(mode="after")
    def _has_action(self):
        if not self.carrier_id.strip() and not self.warehouse_id.strip():
            raise ValueError("carrier_id or warehouse_id is required")
        self.name = self.name.strip()
        self.carrier_id = self.carrier_id.strip()
        self.warehouse_id = self.warehouse_id.strip()
        return self


class FulfillmentRulePatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=128)
    priority: int | None = Field(default=None, ge=0, le=1_000_000)
    enabled: bool | None = None
    conditions: dict | None = None
    carrier_id: str | None = Field(default=None, max_length=36)
    warehouse_id: str | None = Field(default=None, max_length=36)

    @field_validator("conditions")
    @classmethod
    def _conditions(cls, value):
        return None if value is None else normalize_conditions(value)


class FulfillmentRulePreviewIn(BaseModel):
    order_id: str = Field(min_length=1, max_length=64)


def _snapshot(row: ErpFulfillmentRule) -> dict:
    return {
        "id": row.id,
        "name": row.name,
        "priority": int(row.priority or 0),
        "enabled": bool(row.enabled),
        "conditions": dict(row.conditions_json or {}),
        "carrier_id": row.carrier_id or "",
        "warehouse_id": row.warehouse_id or "",
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
    }


async def _rule(db, tenant_id: str, rule_id: str) -> ErpFulfillmentRule:
    row = await db.scalar(select(ErpFulfillmentRule).where(
        ErpFulfillmentRule.tenant_id == tenant_id,
        ErpFulfillmentRule.id == rule_id))
    if row is None:
        raise HTTPException(404, "fulfillment rule not found")
    return row


async def _validate_actions(db, tenant_id: str, *, carrier_id: str,
                            warehouse_id: str) -> None:
    if not carrier_id and not warehouse_id:
        raise HTTPException(422, "carrier_id or warehouse_id is required")
    if carrier_id:
        carrier = await db.scalar(select(ErpCarrier.id).where(
            ErpCarrier.tenant_id == tenant_id,
            ErpCarrier.id == carrier_id,
            ErpCarrier.is_active.is_(True)))
        if carrier is None:
            raise HTTPException(422, "active carrier not found")
    if warehouse_id:
        warehouse = await db.scalar(select(ErpWarehouse.id).where(
            ErpWarehouse.tenant_id == tenant_id,
            ErpWarehouse.id == warehouse_id,
            ErpWarehouse.active.is_(True)))
        if warehouse is None:
            raise HTTPException(422, "active warehouse not found")


@router.get("")
async def list_rules(auth: AuthContext = Depends(get_auth), db=Depends(get_db)):
    rows = (await db.scalars(select(ErpFulfillmentRule).where(
        ErpFulfillmentRule.tenant_id == auth.tenant_id).order_by(
            ErpFulfillmentRule.priority.asc(),
            ErpFulfillmentRule.created_at.asc(),
            ErpFulfillmentRule.id.asc()))).all()
    return {"rules": [_snapshot(row) for row in rows]}


@router.post("")
async def create_rule(req: FulfillmentRuleIn,
                      auth: AuthContext = Depends(_operator),
                      db=Depends(get_db)):
    await _validate_actions(
        db, auth.tenant_id, carrier_id=req.carrier_id,
        warehouse_id=req.warehouse_id)
    row = ErpFulfillmentRule(
        tenant_id=auth.tenant_id, name=req.name, priority=req.priority,
        enabled=req.enabled, conditions_json=req.conditions,
        carrier_id=req.carrier_id, warehouse_id=req.warehouse_id)
    db.add(row)
    try:
        await db.flush()
    except IntegrityError as exc:
        await db.rollback()
        raise HTTPException(409, "fulfillment rule name already exists") from exc
    record_audit(
        db, auth, action="fulfillment_rule.created",
        entity_type="fulfillment_rule", entity_id=row.id,
        after=_snapshot(row))
    await db.commit()
    return {"rule": _snapshot(row)}


@router.patch("/{rule_id}")
async def update_rule(rule_id: str, req: FulfillmentRulePatch,
                      auth: AuthContext = Depends(_operator),
                      db=Depends(get_db)):
    row = await _rule(db, auth.tenant_id, rule_id)
    before = _snapshot(row)
    values = req.model_dump(exclude_unset=True)
    if "name" in values:
        values["name"] = str(values["name"] or "").strip()
    if "carrier_id" in values:
        values["carrier_id"] = str(values["carrier_id"] or "").strip()
    if "warehouse_id" in values:
        values["warehouse_id"] = str(values["warehouse_id"] or "").strip()
    if "conditions" in values:
        values["conditions_json"] = values.pop("conditions") or {}
    carrier_id = values.get("carrier_id", row.carrier_id or "")
    warehouse_id = values.get("warehouse_id", row.warehouse_id or "")
    await _validate_actions(
        db, auth.tenant_id, carrier_id=carrier_id,
        warehouse_id=warehouse_id)
    for key, value in values.items():
        setattr(row, key, value)
    row.updated_at = datetime.utcnow()
    try:
        await db.flush()
    except IntegrityError as exc:
        await db.rollback()
        raise HTTPException(409, "fulfillment rule name already exists") from exc
    record_audit(
        db, auth, action="fulfillment_rule.updated",
        entity_type="fulfillment_rule", entity_id=row.id,
        before=before, after=_snapshot(row))
    await db.commit()
    return {"rule": _snapshot(row)}


@router.delete("/{rule_id}")
async def delete_rule(rule_id: str, auth: AuthContext = Depends(_operator),
                      db=Depends(get_db)):
    row = await _rule(db, auth.tenant_id, rule_id)
    before = _snapshot(row)
    await db.delete(row)
    record_audit(
        db, auth, action="fulfillment_rule.deleted",
        entity_type="fulfillment_rule", entity_id=rule_id,
        before=before)
    await db.commit()
    return {"ok": True}


@router.post("/preview")
async def preview_rule(req: FulfillmentRulePreviewIn,
                       auth: AuthContext = Depends(get_auth),
                       db=Depends(get_db)):
    try:
        order = await erp_order_client.order_detail(
            req.order_id, auth.tenant_id, db=db)
    except Exception as exc:
        status = getattr(exc, "status_code", 503)
        detail = getattr(exc, "detail", "order authority unavailable")
        raise HTTPException(status, detail) from exc
    matched = first_matching_rule(
        order, await active_fulfillment_rules(db, auth.tenant_id))
    return {
        "matched": matched is not None,
        "order_id": req.order_id,
        "rule": _snapshot(matched) if matched is not None else None,
    }
