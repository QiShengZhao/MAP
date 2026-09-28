"""Thor workflow test helpers; no legacy or Commerce fixture dependency."""
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from thor.domain.models import AgentDef, Skill, WorkflowDef, WorkflowNodeRun, WorkflowRun
from thor.execution.workflow import WorkflowEngine
from thor.llm_runtime.model_provider import ModelResult
from thor.runtime.tools import ToolDef, ToolRegistry
from thor.scheduling.queue import RunQueue

TENANT = "wf-tenant-1"


# ---------- 数据准备 ----------

async def _add(factory, obj):
    async with factory() as s:
        s.add(obj)
        await s.commit()
    return obj


async def make_agent(factory, name, instructions, tools=None):
    return await _add(factory, AgentDef(
        tenant_id=TENANT, name=name, instructions=instructions,
        model="gpt-4o-mini", tools=tools or [], enabled=True))


async def make_skill(factory, name, instructions):
    return await _add(factory, Skill(
        tenant_id=TENANT, name=name, instructions=instructions,
        enabled=True))


async def make_workflow(factory, name, nodes, edges, enabled=True,
                       on_complete=None):
    return await _add(factory, WorkflowDef(
        tenant_id=TENANT, name=name, nodes=nodes, edges=edges,
        enabled=enabled, on_complete=on_complete or []))


def _register_tool(name, handler):
    ToolRegistry._tools[name] = ToolDef(
        name, {"name": name, "description": "", "parameters": {}}, handler)


def _unregister_tool(name):
    ToolRegistry._tools.pop(name, None)


class FakeRouter:
    """替换 ModelRouter.get()：可编排响应序列 + 调用记录。"""

    def __init__(self):
        self.responses: list[dict] = []
        self.calls: list[tuple] = []

    async def chat(self, model, messages, tools, **kw):
        self.calls.append((model, list(messages), tools))
        r = self.responses.pop(0) if self.responses else {}
        return ModelResult(
            content=r.get("content", "ok"),
            tool_calls=r.get("tool_calls", []),
            usage={"prompt": 10, "completion": 5},
            provider="test", cost_usd=0.0)


@pytest.fixture
async def wf_env(db_engine, redis, monkeypatch):
    from thor.execution import workflow as wf_mod
    from thor.core import db as db_mod
    from thor.core import redis_client as rc
    from thor.platform_services.billing import BillingService
    from thor.llm_runtime import approval as approval_mod
    from thor.llm_runtime import budget as budget_mod
    from thor.llm_runtime.model_router import ModelRouter

    factory = async_sessionmaker(db_engine, expire_on_commit=False)

    @asynccontextmanager
    async def _factory():
        async with factory() as s:
            yield s

    async def _get_redis():
        return redis

    router = FakeRouter()
    monkeypatch.setattr(db_mod, "session_factory", _factory)
    monkeypatch.setattr(db_mod, "SessionLocal", factory)
    monkeypatch.setattr(rc, "get_redis", _get_redis)
    monkeypatch.setattr(rc, "redis_client", redis)
    monkeypatch.setattr(budget_mod, "redis_client", redis)
    monkeypatch.setattr(wf_mod, "redis_client", redis)  # 引擎内直接绑定值
    monkeypatch.setattr(approval_mod, "redis_client", redis)  # 审批服务绑定值
    monkeypatch.setattr(ModelRouter, "get", lambda: router)
    async def _no_token(db, tid):
        return ""
    async def _quota_ok(db, tid):
        return True
    monkeypatch.setattr(BillingService, "get_tenant_newapi_token",
                        _no_token)
    monkeypatch.setattr(BillingService, "check_monthly_quota", _quota_ok)
    async def _no_mcp(db, tid):
        return {}
    monkeypatch.setattr(wf_mod, "load_mcp_tools", _no_mcp)
    async def _no_enqueue(*a, **kw):
        return True
    monkeypatch.setattr(RunQueue, "enqueue", _no_enqueue)
    return SimpleNamespace(factory=factory, router=router, redis=redis)


async def run_workflow(env, wf, payload=None):
    """start + execute 全流程，返回 (outcome, run, {node_id: row})。"""
    async with env.factory() as db:
        run = await WorkflowEngine.start(
            db, tenant_id=TENANT, workflow=wf, payload=payload or {})
    outcome = await WorkflowEngine(TENANT, run.id).execute()
    async with env.factory() as db:
        run2 = await db.get(WorkflowRun, run.id)
        rows = (await db.execute(select(WorkflowNodeRun).where(
            WorkflowNodeRun.run_id == run.id))).scalars().all()
    return outcome, run2, {r.node_id: r for r in rows}
