"""3I4–3I6 数据质量、资产目录与商家标准报表 API。"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, Depends, HTTPException, Query

from app.analytics.data_catalog import DataCatalog
from app.analytics.data_quality import (CORE_TABLES, DQRule, QualityResult,
                                         QualityStore, run_quality_checks,
                                         quality_store)
from app.analytics.reports import ReportService, report_service
from app.api.deps import AuthContext, get_auth
from app.infra.data_quality_repo import (alerts as db_alerts,
                                          latest_runs, list_rules,
                                          persist_result, seed_core_rules,
                                          trend as db_trend, upsert_rule)
from app.infra.db import get_db_for
from app.infra.db_bindings import PLATFORM, SUPPORT
from app.infra.report_subscription_repo import (create_idempotent,
                                                 list_subscriptions)

get_db_quality = get_db_for(PLATFORM)
get_db_support = get_db_for(SUPPORT)

router = APIRouter(tags=["data-platform"])

_catalog_sources: dict[str, list[Any]] = {"metrics": [], "datasets": [], "tables": [
    {"name": name, "description": "3I 核心数据表"} for name in CORE_TABLES
], "lineage": []}
_catalog = DataCatalog(tables=_catalog_sources["tables"])


def configure_catalog(*, metrics: list[Any] = (), datasets: list[Any] = (),
                      tables: list[Any] = (), lineage: list[Any] = ()) -> None:
    """由 Registry/Data API 启动装配调用；目录本身不成为元数据 Authority。"""
    global _catalog, _catalog_sources
    _catalog_sources = {"metrics": metrics, "datasets": datasets, "tables": tables,
                        "lineage": lineage}
    _catalog = DataCatalog(metrics=metrics, datasets=datasets, tables=tables,
                           lineage=lineage, quality=quality_store.latest())


def configure_report_service(service: ReportService) -> None:
    global report_service
    report_service = service


@router.get("/v1/data-quality/rules")
async def list_quality_rules(auth: AuthContext = Depends(get_auth),
                             db=Depends(get_db_quality)) -> dict[str, Any]:
    rows = await list_rules(db, tenant_id=auth.tenant_id)
    await db.commit()
    return {"rules": [{"id": r.id, "tenant_id": r.tenant_id, "rule_id": r.rule_id,
                        "table": r.table_name, "kind": r.rule_type,
                        "threshold": r.threshold, "severity": r.severity,
                        "description": r.description, "enabled": r.enabled} for r in rows]}


@router.post("/v1/data-quality/rules", status_code=201)
async def create_quality_rule(body: dict[str, Any] = Body(...),
                              auth: AuthContext = Depends(get_auth),
                              db=Depends(get_db_quality)) -> dict[str, Any]:
    """声明式规则入口；同 rule_id 更新配置，避免调度重试生成重复规则。"""
    try:
        rule = DQRule(rule_id=str(body["rule_id"]), table=str(body["table"]),
                      kind=str(body["kind"]), threshold=float(body.get("threshold", 0)),
                      severity=str(body.get("severity", "critical")),
                      description=str(body.get("description", "")),
                      enabled=bool(body.get("enabled", True)))
    except (KeyError, TypeError, ValueError) as exc:
        raise HTTPException(422, f"invalid DQ rule: {exc}") from exc
    row = await upsert_rule(db, rule, tenant_id=auth.tenant_id)
    await db.commit()
    return {"id": row.id, "tenant_id": row.tenant_id, "rule_id": row.rule_id,
            "table": row.table_name, "kind": row.rule_type,
            "threshold": row.threshold, "severity": row.severity,
            "description": row.description, "enabled": row.enabled}


@router.post("/v1/data-quality/run")
async def run_quality(body: dict[str, Any] = Body(...),
                      auth: AuthContext = Depends(get_auth),
                      db=Depends(get_db_quality),
                      support_db=Depends(get_db_support)) -> dict[str, Any]:
    table = str(body.get("table", ""))
    if not table:
        raise HTTPException(422, "table is required")
    observations = body.get("observations", body)
    rows = await list_rules(db, tenant_id=auth.tenant_id)
    rules = tuple(DQRule(rule_id=r.rule_id, table=r.table_name, kind=r.rule_type,
                         threshold=r.threshold, severity=r.severity,
                         description=r.description, enabled=r.enabled) for r in rows)
    result = run_quality_checks(table, observations, rules)
    run = await persist_result(db, result, tenant_id=auth.tenant_id,
                               observations=observations)
    await db.commit()
    if result.alerts and body.get("notify", True):
        await _enqueue_quality_alerts(support_db, auth.tenant_id, run.id,
                                      result.alerts, recipient=str(body.get("recipient", "")))
        await support_db.commit()
    quality_store._results.append(result)  # compatibility for injected catalog adapters
    return result.public() | {"run_id": run.id, "persisted": True}


@router.get("/v1/data-quality/results")
async def quality_results(table: str | None = Query(None),
                          days: int = Query(0, ge=0, le=365),
                          auth: AuthContext = Depends(get_auth),
                          db=Depends(get_db_quality)) -> dict[str, Any]:
    if days:
        if not table:
            raise HTTPException(422, "table is required for trend query")
        rows = await db_trend(db, tenant_id=auth.tenant_id, table=table, days=days)
    else:
        rows = await latest_runs(db, tenant_id=auth.tenant_id, table=table)
    return {"results": [_run_public(r) for r in rows]}


@router.get("/v1/data-quality/alerts")
async def quality_alerts(table: str | None = Query(None),
                         auth: AuthContext = Depends(get_auth),
                         db=Depends(get_db_quality)) -> dict[str, Any]:
    rows = await db_alerts(db, tenant_id=auth.tenant_id, table=table)
    return {"alerts": [_alert_public(r) for r in rows]}


def _run_public(row: Any) -> dict[str, Any]:
    return {"run_id": row.id, "tenant_id": row.tenant_id, "table": row.table_name,
            "score": row.score, "status": row.status, "observations": row.observations,
            "checks": row.checks, "checked_at": row.checked_at.isoformat()}


def _alert_public(row: Any) -> dict[str, Any]:
    return {"id": row.id, "run_id": row.run_id, "tenant_id": row.tenant_id,
            "table": row.table_name, "rule_id": row.rule_id,
            "severity": row.severity, "message": row.message,
            "status": row.status, "created_at": row.created_at.isoformat()}


def _subscription_public(row: Any, *, created: bool | None = None) -> dict[str, Any]:
    data = {"id": row.id, "tenant_id": row.tenant_id, "user_id": row.user_id,
            "report_type": row.report_type, "channel": row.channel,
            "schedule": row.schedule, "parameters": row.parameters,
            "enabled": row.enabled, "idempotency_key": row.idempotency_key,
            "last_sent_at": row.last_sent_at.isoformat() if row.last_sent_at else None}
    if created is not None:
        data["created"] = created
    return data


async def _enqueue_quality_alerts(db, tenant_id: str, run_id: str,
                                 alerts: tuple[dict[str, Any], ...], *, recipient: str = "") -> None:
    """复用 E1 outbox；不直接发邮件/站内消息。"""
    from MAPstore.services.shop_erp import apac_market
    for alert in alerts:
        await apac_market.enqueue_notification(
            db, tenant_id=tenant_id, recipient=recipient,
            subject=f"数据质量告警 · {alert['table']}", body=alert["message"],
            idempotency_key=f"dq:{run_id}:{alert['rule_id']}",
            payload={"kind": "data_quality", "run_id": run_id, **alert})


@router.post("/v1/erp/reports/subscriptions", status_code=201)
@router.post("/v1/data/reports/subscriptions", status_code=201)
async def create_report_subscription(body: dict[str, Any] = Body(...),
                                     auth: AuthContext = Depends(get_auth),
                                     db=Depends(get_db_support)) -> dict[str, Any]:
    report_type = str(body.get("report_type", "merchant_daily"))
    channel = str(body.get("channel", "email"))
    if report_type not in {"merchant_daily", "conversion_funnel", "inventory_turnover"}:
        raise HTTPException(422, "unsupported report_type")
    if channel not in {"email", "in_app"}:
        raise HTTPException(422, "report subscriptions support email and in_app only")
    key = str(body.get("idempotency_key", "")).strip()
    if not key:
        raise HTTPException(422, "idempotency_key is required")
    user_id = str(body.get("user_id", auth.user_id))
    parameters = dict(body.get("parameters") or {})
    row, created = await create_idempotent(
        db, tenant_id=auth.tenant_id, user_id=user_id,
        report_type=report_type, channel=channel,
        schedule=str(body.get("schedule", "daily")), parameters=parameters,
        idempotency_key=key)
    await db.commit()
    return _subscription_public(row, created=created)


@router.get("/v1/erp/reports/subscriptions")
@router.get("/v1/data/reports/subscriptions")
async def get_report_subscriptions(auth: AuthContext = Depends(get_auth),
                                   db=Depends(get_db_support)) -> dict[str, Any]:
    rows = await list_subscriptions(db, tenant_id=auth.tenant_id)
    return {"subscriptions": [_subscription_public(row) for row in rows]}


@router.get("/v1/data-catalog/assets")
@router.get("/v1/catalog/assets")
async def catalog_assets(q: str = Query(""), asset_type: str | None = Query(None),
                         limit: int = Query(100, ge=1, le=500),
                         auth: AuthContext = Depends(get_auth),
                         db=Depends(get_db_quality)) -> dict[str, Any]:
    quality = await latest_runs(db, tenant_id=auth.tenant_id)
    catalog = DataCatalog(**_catalog_sources, quality=quality)
    return {"assets": catalog.public(query=q, asset_type=asset_type, limit=limit),
            "total": len(catalog.search(q, asset_type=asset_type, limit=500))}


@router.get("/v1/data-catalog/assets/{asset_id}")
@router.get("/v1/catalog/assets/{asset_id}")
async def catalog_asset(asset_id: str, auth: AuthContext = Depends(get_auth),
                        db=Depends(get_db_quality)) -> dict[str, Any]:
    catalog = DataCatalog(**_catalog_sources, quality=await latest_runs(db, tenant_id=auth.tenant_id))
    asset = catalog.get(asset_id)
    if asset is None:
        raise HTTPException(404, "asset not found")
    return {"asset": asset.public(), "lineage": catalog.lineage_for(asset_id)}


@router.get("/v1/data-catalog/assets/{asset_id}/lineage")
@router.get("/v1/catalog/assets/{asset_id}/lineage")
async def catalog_lineage(asset_id: str, auth: AuthContext = Depends(get_auth),
                          db=Depends(get_db_quality)) -> dict[str, Any]:
    catalog = DataCatalog(**_catalog_sources, quality=await latest_runs(db, tenant_id=auth.tenant_id))
    if catalog.get(asset_id) is None:
        raise HTTPException(404, "asset not found")
    return {"asset_id": asset_id, "edges": catalog.lineage_for(asset_id)}


async def _daily(date_from: str | None, date_to: str | None, auth: AuthContext) -> dict[str, Any]:
    return await report_service.daily(auth.tenant_id, date_from=date_from, date_to=date_to)


@router.get("/v1/erp/reports/daily")
@router.get("/v1/data/reports/daily")
async def merchant_daily(date_from: str | None = Query(None), date_to: str | None = Query(None),
                         auth: AuthContext = Depends(get_auth)) -> dict[str, Any]:
    try:
        return await _daily(date_from, date_to, auth)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.get("/v1/erp/reports/funnel")
@router.get("/v1/data/reports/funnel")
async def conversion_funnel(date_from: str | None = Query(None), date_to: str | None = Query(None),
                            channel: str | None = Query(None),
                            auth: AuthContext = Depends(get_auth)) -> dict[str, Any]:
    try:
        return await report_service.funnel(auth.tenant_id, date_from=date_from, date_to=date_to,
                                          channel=channel)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.get("/v1/erp/reports/inventory-turnover")
@router.get("/v1/data/reports/inventory-turnover")
async def inventory_turnover(date_from: str | None = Query(None), date_to: str | None = Query(None),
                             auth: AuthContext = Depends(get_auth)) -> dict[str, Any]:
    try:
        return await report_service.inventory_turnover(auth.tenant_id, date_from=date_from,
                                                       date_to=date_to)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
