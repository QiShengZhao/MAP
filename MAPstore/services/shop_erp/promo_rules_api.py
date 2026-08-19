"""ERP 促销规则薄封装（C3-5）。

真正创建/启停规则的服务层函数在 ``MAPstore.services.shop_order.promo_engine``；
这里只负责 HTTP 形状、租户隔离与审计，禁止 UI 直写 ``shop_promo_rules``。
"""
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.api.deps import AuthContext, get_auth, require_role
from app.domain.models import ShopPromoRule
from app.infra.db import get_db_for
from app.infra.db_bindings import CATALOG
from MAPstore.services.shop_erp.audit import record_audit
from MAPstore.services.shop_order.promo_engine import (
    create_promo_rule, set_promo_active)


router = APIRouter(prefix="/v1/erp/shop/promo-rules", tags=["shop-erp-promo"])
get_db_erp = get_db_for(CATALOG)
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


def _public(rule: ShopPromoRule) -> dict:
    return {
        "id": rule.id,
        "name": rule.name,
        "kind": rule.kind,
        "payload": rule.payload,
        "stack_group": rule.stack_group,
        "exclusive": rule.exclusive,
        "starts_at": rule.starts_at.isoformat() if rule.starts_at else None,
        "ends_at": rule.ends_at.isoformat() if rule.ends_at else None,
        "priority": rule.priority,
        "active": rule.active,
        "created_at": rule.created_at.isoformat(),
    }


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


@router.get("")
async def list_promo_rules(auth: AuthContext = Depends(get_auth),
                           db=Depends(get_db_erp)):
    rows = (await db.scalars(select(ShopPromoRule).where(
        ShopPromoRule.tenant_id == auth.tenant_id)
        .order_by(ShopPromoRule.priority,
                  ShopPromoRule.created_at.desc()).limit(500))).all()
    return {"rules": [_public(row) for row in rows]}


@router.post("")
async def create_promo_rule_api(req: PromoRuleIn,
                                auth: AuthContext = Depends(_erp_admin),
                                db=Depends(get_db_erp)):
    _validate(req)
    rule = await create_promo_rule(
        db, tenant_id=auth.tenant_id, name=req.name.strip(), kind=req.kind,
        payload=req.payload, stack_group=req.stack_group,
        exclusive=req.exclusive, starts_at=_parse_dt(req.starts_at),
        ends_at=_parse_dt(req.ends_at), priority=req.priority,
        active=req.active)
    await db.flush()
    record_audit(db, auth, action="promo_rule.created",
                 entity_type="shop_promo_rules", entity_id=rule.id,
                 after=_public(rule))
    await db.commit()
    return _public(rule)


@router.patch("/{rule_id}/active")
async def set_promo_rule_active(rule_id: str, req: PromoRuleActiveIn,
                                auth: AuthContext = Depends(_erp_admin),
                                db=Depends(get_db_erp)):
    rule = await set_promo_active(db, rule_id=rule_id,
                                  tenant_id=auth.tenant_id,
                                  active=req.active)
    if rule is None:
        raise HTTPException(404, "promo rule not found")
    record_audit(db, auth, action="promo_rule.active_changed",
                 entity_type="shop_promo_rules", entity_id=rule.id,
                 after=_public(rule))
    await db.commit()
    return _public(rule)
