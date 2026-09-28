"""ERP 促销规则薄封装（C3-5）。

真正创建/启停规则的服务层函数在 ``MAPstore.services.shop_order.promo_engine``；
这里只负责 HTTP 形状、租户隔离与审计，禁止 UI 直写 ``shop_promo_rules``。
"""
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from MAPstore.runtime.auth import AuthContext, get_auth, require_role
from MAPstore.core.database import get_db_for
from MAPstore.core.db_bindings import ERP
from MAPstore.runtime.catalog_client import CommerceCatalogClient as CatalogClient, catalog_client
from MAPstore.runtime.order_client import order_client
from MAPstore.services.shop_erp.audit import record_audit


router = APIRouter(prefix="/v1/erp/shop/promo-rules", tags=["shop-erp-promo"])
get_db_erp = get_db_for(ERP)
_erp_admin = require_role("owner", "admin")

RULE_KINDS = frozenset({"threshold", "step", "bogo", "bundle",
                        "flash", "member"})


class PromoRuleIn(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    kind: str
    payload: dict = Field(default_factory=dict)
    stack_group: str = Field(default="", max_length=64)
    exclusive: bool = False
    starts_at: str | None = None
    ends_at: str | None = None
    priority: int = Field(default=100, ge=0)
    active: bool = True


class PromoRuleActiveIn(BaseModel):
    active: bool


def _parse_dt(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).replace(
            tzinfo=None)
    except ValueError as exc:
        raise HTTPException(422, "datetime must be ISO format") from exc


def _public(rule: dict) -> dict:
    return {k: rule.get(k) for k in (
        "id", "name", "kind", "payload", "stack_group", "exclusive",
        "starts_at", "ends_at", "priority", "active", "version", "created_at")}


def _validate(req: PromoRuleIn) -> None:
    if req.kind not in RULE_KINDS:
        raise HTTPException(422, f"unknown kind: {req.kind}")
    if req.kind == "threshold":
        if int(req.payload.get("min_cents") or 0) < 0 or \
                int(req.payload.get("off_cents") or 0) <= 0:
            raise HTTPException(422, "threshold needs min_cents and off_cents")
    elif req.kind == "step":
        if int(req.payload.get("step_cents") or 0) <= 0 or \
                int(req.payload.get("off_cents") or 0) <= 0:
            raise HTTPException(422, "step needs step_cents and off_cents")
    elif req.kind == "bogo":
        if int(req.payload.get("buy_qty") or 0) <= 0 or \
                int(req.payload.get("free_qty") or 0) <= 0:
            raise HTTPException(422, "bogo needs buy_qty and free_qty")
    elif req.kind == "bundle":
        if not req.payload.get("product_ids"):
            raise HTTPException(422, "bundle needs product_ids")
        if int(req.payload.get("off_cents") or 0) <= 0:
            raise HTTPException(422, "bundle needs positive off_cents")
    elif req.kind == "flash":
        if not 1 <= int(req.payload.get("off_percent") or 0) <= 100:
            raise HTTPException(422, "flash needs off_percent 1-100")
    elif req.kind == "member":
        if not req.payload.get("tier"):
            raise HTTPException(422, "member needs tier")
        if not 1 <= int(req.payload.get("off_percent") or 0) <= 100:
            raise HTTPException(422, "member needs off_percent 1-100")


class StorefrontActivityIn(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    kind: str
    discount_payload: dict = Field(default_factory=dict)
    collection_handle: str = Field(min_length=1, max_length=64)
    market_countries: list[str] = Field(default_factory=list, max_length=100)
    requires_login: bool = False
    member_tiers: list[str] = Field(default_factory=list, max_length=20)
    starts_at: str = Field(min_length=1, max_length=64)
    ends_at: str = Field(min_length=1, max_length=64)
    priority: int = Field(default=100, ge=0)
    active: bool = True


def _activity_request_payload(req: StorefrontActivityIn,
                              product_ids: list[str]) -> dict:
    handle = req.collection_handle.strip().lower()
    markets = sorted({value.strip().upper() for value in req.market_countries
                      if value.strip()})
    if any(len(value) != 2 or not value.isalpha() for value in markets):
        raise HTTPException(422, "market_countries must be ISO alpha-2 codes")
    tiers = sorted({value.strip() for value in req.member_tiers if value.strip()})
    if not product_ids:
        raise HTTPException(422, "collection has no active products")
    payload = dict(req.discount_payload or {})
    payload["activity"] = {
        "collection_handle": handle,
        "product_ids": list(product_ids),
        "market_countries": markets,
        "eligibility": {"requires_login": bool(req.requires_login),
                         "member_tiers": tiers},
    }
    return payload


async def _validated_activity(auth: AuthContext, req: StorefrontActivityIn,
                              db) -> tuple[dict, datetime, datetime]:
    if req.kind not in RULE_KINDS:
        raise HTTPException(422, f"unknown kind: {req.kind}")
    start = _parse_dt(req.starts_at)
    end = _parse_dt(req.ends_at)
    if start is None or end is None or start >= end:
        raise HTTPException(422, "activity start must be before end")
    collection = await catalog_client.collection_product_ids(
        auth.tenant_id, req.collection_handle.strip().lower(), db=db)
    if not collection.get("exists"):
        raise HTTPException(422, "collection not found or has no active products")
    payload = _activity_request_payload(req, collection.get("product_ids", []))
    _validate(PromoRuleIn(name=req.name, kind=req.kind, payload=payload,
                          starts_at=req.starts_at, ends_at=req.ends_at,
                          priority=req.priority, active=req.active))
    return payload, start, end


def _activity_public(rule: dict) -> dict | None:
    payload = rule.get("payload") or {}
    activity = payload.get("activity")
    if not isinstance(activity, dict) or not activity.get("collection_handle"):
        return None
    return {**_public(rule), "activity": activity,
            "collection_handle": activity.get("collection_handle", ""),
            "market_countries": activity.get("market_countries", []),
            "eligibility": activity.get("eligibility", {}),
            "discount_payload": {k: v for k, v in payload.items()
                                  if k != "activity"}}


@router.get("/activities")
async def list_storefront_activities(auth: AuthContext = Depends(get_auth),
                                     db=Depends(get_db_erp)):
    rows = await order_client.promo_rules(auth.tenant_id, db=db)
    activities = [_activity_public(row) for row in rows]
    return {"activities": [row for row in activities if row is not None]}


@router.post("/activities")
async def create_storefront_activity(req: StorefrontActivityIn,
                                     auth: AuthContext = Depends(_erp_admin),
                                     db=Depends(get_db_erp)):
    payload, start, end = await _validated_activity(auth, req, db)
    rule = await order_client.create_promo_rule({
        "tenant_id": auth.tenant_id, "name": req.name.strip(), "kind": req.kind,
        "payload": payload, "stack_group": "", "exclusive": False,
        "starts_at": start, "ends_at": end, "priority": req.priority,
        "active": req.active}, db=db)
    public = _activity_public(rule)
    record_audit(db, auth, action="storefront_activity.created",
                 entity_type="shop_promo_rules", entity_id=rule["id"],
                 after=public or {})
    await db.commit()
    return public


@router.put("/activities/{rule_id}")
async def update_storefront_activity(rule_id: str, req: StorefrontActivityIn,
                                     expected_version: int = Query(..., ge=1),
                                     auth: AuthContext = Depends(_erp_admin),
                                     db=Depends(get_db_erp)):
    payload, start, end = await _validated_activity(auth, req, db)
    result = await order_client.update_promo_rule(rule_id, {
        "tenant_id": auth.tenant_id, "expected_version": expected_version,
        "name": req.name.strip(), "kind": req.kind, "payload": payload,
        "stack_group": "", "exclusive": False,
        "starts_at": start, "ends_at": end, "priority": req.priority,
        "active": req.active}, db=db)
    if result is None:
        raise HTTPException(404, "promo activity not found")
    public = _activity_public(result)
    record_audit(db, auth, action="storefront_activity.updated",
                 entity_type="shop_promo_rules", entity_id=rule_id,
                 after=public or {})
    await db.commit()
    return public


@router.get("")
async def list_promo_rules(auth: AuthContext = Depends(get_auth),
                           db=Depends(get_db_erp)):
    rows = await order_client.promo_rules(auth.tenant_id, db=db)
    return {"rules": [_public(row) for row in rows]}


@router.post("")
async def create_promo_rule_api(req: PromoRuleIn,
                                auth: AuthContext = Depends(_erp_admin),
                                db=Depends(get_db_erp)):
    _validate(req)
    rule = await order_client.create_promo_rule({
        "tenant_id": auth.tenant_id, "name": req.name.strip(), "kind": req.kind,
        "payload": req.payload, "stack_group": req.stack_group,
        "exclusive": req.exclusive, "starts_at": _parse_dt(req.starts_at),
        "ends_at": _parse_dt(req.ends_at), "priority": req.priority,
        "active": req.active}, db=db)
    record_audit(db, auth, action="promo_rule.created",
                 entity_type="shop_promo_rules", entity_id=rule["id"],
                 after=_public(rule))
    await db.commit()
    return _public(rule)


@router.patch("/{rule_id}/active")
async def set_promo_rule_active(rule_id: str, req: PromoRuleActiveIn,
                                auth: AuthContext = Depends(_erp_admin),
                                db=Depends(get_db_erp)):
    rule = await order_client.set_promo_active(
        rule_id, auth.tenant_id, req.active, db=db)
    if rule is None:
        raise HTTPException(404, "promo rule not found")
    record_audit(db, auth, action="promo_rule.active_changed",
                 entity_type="shop_promo_rules", entity_id=rule["id"],
                 after=_public(rule))
    await db.commit()
    return _public(rule)
