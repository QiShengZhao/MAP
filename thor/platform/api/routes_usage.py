from datetime import datetime, timedelta
from fastapi import APIRouter, Depends
from sqlalchemy import select, func
from thor_platform.db import get_db
from thor_platform.config import settings
from thor.api.deps import get_auth
from thor.domain.models import UsageRecord
from thor.data.analytics.data_api import data_api, shape_endpoint_response

router = APIRouter(prefix="/v1/usage", tags=["usage"])

async def _usage_summary_legacy(days: int = 30, auth=Depends(get_auth), db=Depends(get_db)):
    since = datetime.utcnow() - timedelta(days=days)
    rows = (await db.execute(
        select(UsageRecord.kind, func.sum(UsageRecord.quantity))
        .where(UsageRecord.tenant_id == auth.tenant_id,
               UsageRecord.created_at >= since)
        .group_by(UsageRecord.kind))).all()
    return {kind: int(total or 0) for kind, total in rows}


@router.get("/summary")
async def usage_summary(days: int = 30, auth=Depends(get_auth), db=Depends(get_db)):
    if getattr(settings, "ANALYTICS_DATA_API_ENABLED", True):
        try:
            result = await data_api.query_async(
                "usage_summary", tenant_id=auth.tenant_id, env="prod",
                dimensions={"days": days, "_db": db})
            return shape_endpoint_response("usage_summary", result)
        except Exception:
            if not getattr(settings, "ANALYTICS_PG_FALLBACK_ENABLED", False):
                raise
    return await _usage_summary_legacy(days, auth, db)

@router.get("/budget")
async def budget_status(auth=Depends(get_auth), db=Depends(get_db)):
    from thor.platform_services.policy import PolicyService
    from thor.llm_runtime.budget import BudgetGuard
    policy = await PolicyService.get(db, auth.tenant_id)
    return await BudgetGuard.status(auth.tenant_id, policy)

@router.get("/budget/forecast")
async def budget_forecast(auth=Depends(get_auth), db=Depends(get_db)):
    from thor.platform_services.policy import PolicyService
    from thor.platform_services.burn_monitor import BurnRateMonitor
    from thor.platform_services.cost_timeseries import CostTimeseries
    policy = await PolicyService.get(db, auth.tenant_id)
    series = await CostTimeseries.recent_minutes(auth.tenant_id, 30)
    report = await BurnRateMonitor.analyze_tenant(auth.tenant_id, policy)
    return {"series_30min": series, "forecast": report or {"level": "ok"}}
