"""ERP Agent 通用工具执行器。"""
import inspect
from datetime import datetime
from typing import Any, Awaitable, Callable

from sqlalchemy import select

from MAPstore.backend.domain.erp_models import ErpAgentAction
from MAPstore.services.shop_erp.agent_tools import get_tool


def _now() -> datetime:
    return datetime.utcnow()


async def execute_tool(
    db, auth, run_id: str, tool_name: str, input_json: dict,
    handler: Callable[[dict], Any | Awaitable[Any]], *, approved: bool = False,
) -> dict:
    """执行一个白名单工具；同一 run/tool 幂等返回原结果。"""
    spec = get_tool(tool_name)
    existing = await db.scalar(select(ErpAgentAction).where(
        ErpAgentAction.tenant_id == auth.tenant_id,
        ErpAgentAction.run_id == run_id,
        ErpAgentAction.tool_name == tool_name,
        ErpAgentAction.status == "succeeded"))
    if existing:
        return existing.output_json or {}
    if spec.requires_approval and not approved:
        raise PermissionError(f"tool requires approval: {tool_name}")
    action = ErpAgentAction(
        tenant_id=auth.tenant_id, run_id=run_id, tool_name=tool_name,
        risk_level=spec.risk, status="running",
        requires_approval=spec.requires_approval,
        idempotency_key=f"{run_id}:{tool_name}", input_json=input_json,
        started_at=_now())
    db.add(action)
    await db.flush()
    try:
        output = handler(input_json)
        if inspect.isawaitable(output):
            output = await output
        output = output if isinstance(output, dict) else {"value": output}
        action.status = "succeeded"
        action.output_json = output
        action.completed_at = _now()
        return output
    except Exception as exc:  # noqa: BLE001
        action.status = "failed"
        action.error = str(exc)[:2000]
        action.completed_at = _now()
        raise
