"""ERP Agent 运行时：计划、工具动作、审批和结果均可追踪。"""
import hashlib
import json
from datetime import datetime

from sqlalchemy import select

from app.domain.erp_models import (
    ErpAgentAction, ErpAgentApproval, ErpAgentRun, ErpProductExtra,
    ErpSourceSnapshot,
)
from app.domain.models import Product, ProductVariant
from services.shop_erp.agent_tools import get_tool
from services.shop_erp.audit import record_audit
from services.shop_erp.events import enqueue_event
from services.shop_erp.source_adapters import get_source_adapter


def _now() -> datetime:
    return datetime.utcnow()


def _hash_payload(payload: dict) -> str:
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True,
                     separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _action(db, auth, run_id: str, name: str, *, status: str,
            input_json: dict, output_json: dict | None = None):
    spec = get_tool(name)
    action = ErpAgentAction(
        tenant_id=auth.tenant_id, run_id=run_id, tool_name=name,
        risk_level=spec.risk, status=status,
        requires_approval=spec.requires_approval,
        idempotency_key=f"{run_id}:{name}", input_json=input_json,
        output_json=output_json or {}, started_at=_now(),
        completed_at=_now() if status == "succeeded" else None)
    db.add(action)
    return action


def _normalize(payload: dict, channel: str) -> dict:
    payload = get_source_adapter(channel).normalize(payload)
    variants = []
    for index, raw in enumerate(payload.get("variants") or []):
        sku = str(raw.get("sku") or raw.get("external_sku") or
                  f"SOURCE-{index + 1}").strip()
        variants.append({
            "sku": sku,
            "options": raw.get("options") or {},
            "price_cents": int(raw.get("price_cents") or 0),
            "stock": 0,
            "safety_stock": int(raw.get("safety_stock") or 5),
            "weight_g": int(raw.get("weight_g") or 0),
        })
    return {
        "name": str(payload.get("title") or payload.get("name") or "").strip(),
        "description": str(payload.get("description") or "").strip(),
        "currency": str(payload.get("currency") or "USD").upper(),
        "price_cents": int(payload.get("price_cents") or 0),
        "supplier_cost_cents": int(payload.get("supplier_cost_cents") or 0),
        "shipping_cost_cents": int(payload.get("shipping_cost_cents") or 0),
        "category_id": str(payload.get("category_id") or ""),
        "images": [str(x) for x in (payload.get("images") or []) if x],
        "certifications": payload.get("certifications") or [],
        "battery": bool(payload.get("battery", False)),
        "variants": variants,
    }


def _checks(normalized: dict) -> dict:
    warnings: list[str] = []
    certifications = normalized["certifications"]
    if normalized["battery"] and not certifications:
        warnings.append("battery product has no certifications")
    cost = normalized["supplier_cost_cents"] + normalized["shipping_cost_cents"]
    price = normalized["price_cents"]
    margin = ((price - cost) / price) if price > 0 else 0
    if price <= 0:
        warnings.append("price_cents must be positive")
    if cost > 0 and margin < 0.25:
        warnings.append("estimated gross margin is below 25%")
    return {"warnings": warnings, "risk": "high" if warnings else "low",
            "estimated_margin": round(margin, 4)}


async def start_source_import(db, auth, payload: dict) -> dict:
    channel = str(payload.get("source_channel") or "unknown").strip().lower()
    external_id = str(payload.get("external_product_id") or "").strip()
    if not channel or not external_id:
        raise ValueError("source_channel and external_product_id are required")
    snapshot_hash = _hash_payload(payload)
    idempotency = str(payload.get("idempotency_key") or
                      f"source-import:{channel}:{external_id}:{snapshot_hash}")
    existing = await db.scalar(select(ErpAgentRun).where(
        ErpAgentRun.tenant_id == auth.tenant_id,
        ErpAgentRun.idempotency_key == idempotency))
    if existing:
        return {"run_id": existing.id, "status": existing.status,
                **(existing.output_json or {})}

    run = ErpAgentRun(
        tenant_id=auth.tenant_id, agent_type="source_import",
        status="running", intent="Import and prepare a supplier product",
        idempotency_key=idempotency, requested_by=auth.user_id,
        input_json=payload, started_at=_now())
    db.add(run)
    await db.flush()
    try:
        normalized = _normalize(payload, channel)
    except ValueError:
        run.status = "failed"
        run.error = f"unsupported source channel: {channel}"
        await db.commit()
        raise
    checks = _checks(normalized)
    _action(db, auth, run.id, "source.snapshot.capture", status="succeeded",
            input_json={"source_channel": channel,
                        "external_product_id": external_id},
            output_json={"snapshot_hash": snapshot_hash})
    _action(db, auth, run.id, "product.normalize", status="succeeded",
            input_json=payload, output_json=normalized)
    _action(db, auth, run.id, "compliance.check", status="succeeded",
            input_json=normalized, output_json=checks)
    _action(db, auth, run.id, "pricing.calculate", status="succeeded",
            input_json=normalized,
            output_json={"margin": checks["estimated_margin"],
                         "warnings": checks["warnings"]})

    product = Product(
        tenant_id=auth.tenant_id, name=normalized["name"] or external_id,
        description=normalized["description"],
        price_cents=normalized["price_cents"], currency=normalized["currency"],
        category_id=normalized["category_id"], image_url=(
            normalized["images"][0] if normalized["images"] else ""),
        stock=0, active=False)
    db.add(product)
    await db.flush()
    extra = ErpProductExtra(
        tenant_id=auth.tenant_id, product_id=product.id,
        source_channel=channel, source_url=str(payload.get("source_url") or ""),
        purchase_price_cents=normalized["supplier_cost_cents"],
        tags=["agent-import", channel])
    db.add(extra)
    for variant in normalized["variants"]:
        db.add(ProductVariant(tenant_id=auth.tenant_id, product_id=product.id,
                              **variant))
    _action(db, auth, run.id, "product.create_draft", status="succeeded",
            input_json=normalized,
            output_json={"product_id": product.id, "active": False})
    publish_action = _action(
        db, auth, run.id, "listing.publish", status="proposed",
        input_json={"product_id": product.id, "channel": "self"})
    await db.flush()
    db.add(ErpAgentApproval(
        tenant_id=auth.tenant_id, run_id=run.id, action_id=publish_action.id,
        status="pending", requested_by=auth.user_id))
    snapshot = ErpSourceSnapshot(
        tenant_id=auth.tenant_id, source_channel=channel,
        external_product_id=external_id,
        offer_id=str(payload.get("offer_id") or ""),
        seller_id=str(payload.get("seller_id") or ""),
        source_url=str(payload.get("source_url") or ""),
        snapshot_hash=snapshot_hash, payload=payload,
        status="normalized", product_id=product.id)
    db.add(snapshot)
    run.status = "awaiting_approval"
    run.plan_json = {"steps": ["capture", "normalize", "check", "draft",
                                 "approve", "publish"],
                     "approval_action_id": publish_action.id}
    run.output_json = {"product_id": product.id,
                       "warnings": checks["warnings"],
                       "estimated_margin": checks["estimated_margin"]}
    record_audit(db, auth, action="agent.source_import.created",
                 entity_type="agent_run", entity_id=run.id,
                 after=run.output_json)
    await enqueue_event(
        db, tenant_id=auth.tenant_id, event_type="agent.source_import.created",
        idempotency_key=f"agent-run:{run.id}:created",
        aggregate_type="agent_run", aggregate_id=run.id,
        payload=run.output_json)
    await db.commit()
    return {"run_id": run.id, "status": run.status, **run.output_json}
